from __future__ import annotations

from utils.admin_ui import admin_answer, admin_answer_photo, admin_answer_video, track_admin_ui_msg
import asyncio
import datetime as dt
import html
import re
import json

from aiogram import Router, F
from aiogram.types import Message, CallbackQuery, ReplyKeyboardRemove
from aiogram.fsm.state import StatesGroup, State
from aiogram.fsm.context import FSMContext
from aiogram.exceptions import TelegramBadRequest
from aiogram.utils.keyboard import InlineKeyboardBuilder

from keyboards.admin import admin_timeoff_menu_kb

from config import Config
from database import Database
from keyboards.admin import admin_menu, admin_reply_menu, admin_wipe_confirm_kb

from keyboards.client import main_menu
from keyboards.inline import (
    admin_records_scope_kb,
    admin_records_header_kb,
    admin_appt_actions_kb,
    admin_cancel_reason_kb,
    admin_add_services_kb,
    admin_add_confirm_kb,
    admin_records_day_header_kb,
    admin_records_day_pager_kb,
    admin_calendar_kb,
    admin_day_cards_control_kb,
    admin_timeoff_calendar_kb,
)
from utils.helpers import iso_to_dt
from services.notification_service import queue_client_reminders


async def _cancel_client_reminders(db: Database, appt_id: int) -> None:
    """Отменяет отложенные напоминания клиенту для записи (если они были поставлены)."""
    try:
        await db.execute(
            "UPDATE notifications SET status='cancelled' WHERE appointment_id=? AND target='client' AND kind IN ('remind_24h','remind_2h') AND status='pending'",
            (appt_id,),
        )
    except Exception:
        # не критично
        pass


async def _get_current_location(db, config):
    """Актуальный адрес/карта из БД settings (fallback на config)."""
    addr = (await db.get_setting("master_address")) or getattr(config, "master_address", "") or ""
    raw_map = (await db.get_setting("master_map_url")) or getattr(config, "master_map_url", "") or ""
    # вытащим первую http(s)-ссылку, если в поле лежит лишний текст
    m = re.search(r"https?://\S+", raw_map.strip()) if isinstance(raw_map, str) else None
    map_url = m.group(0) if m else (raw_map.strip() if isinstance(raw_map, str) else "")
    if not (isinstance(map_url, str) and (map_url.startswith("http://") or map_url.startswith("https://"))):
        map_url = ""
    return addr.strip(), map_url.strip()

def _location_message_html(addr: str, map_url: str) -> tuple[str, InlineKeyboardMarkup | None]:
    """Собирает безопасный HTML-блок адреса + кнопку карты (если ссылка валидная)."""
    addr_h = html.escape((addr or "").strip() or "—")
    map_url = (map_url or "").strip()
    kb = None
    if map_url and (map_url.startswith("http://") or map_url.startswith("https://")):
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="🧭 Открыть карту", url=map_url)],
        ])
    text = f"📍 <b>Адрес:</b>\n{addr_h}"
    if map_url:
        # ссылку показываем текстом только если валидная, иначе скрываем (чтобы не было мусора)
        if map_url.startswith("http://") or map_url.startswith("https://"):
            text += f"\n\n🗺 <b>Карта:</b>\n{html.escape(map_url)}"
    return text, kb


router = Router()

# --- Schedule (base working hours) ---
class ScheduleEdit(StatesGroup):
    waiting_value = State()  # ожидание ввода часов/выходного

_DOW_RU = {
    0: "Пн",
    1: "Вт",
    2: "Ср",
    3: "Чт",
    4: "Пт",
    5: "Сб",
    6: "Вс",
}

def _schedule_menu_kb():
    kb = InlineKeyboardBuilder()
    kb.button(text="📋 Показать текущий", callback_data="admin:schedule:show")
    kb.button(text="🗓 ПН–ПТ", callback_data="admin:schedule:set:monfri")
    kb.button(text="🗓 СБ", callback_data="admin:schedule:set:sat")
    kb.button(text="🗓 ВС", callback_data="admin:schedule:set:sun")
    kb.button(text="❌ Закрыть", callback_data="admin:schedule:close")
    kb.adjust(1, 2, 2, 1)
    return kb.as_markup()

async def _render_schedule_text(db: Database) -> str:
    rows = await db.fetchall(
        "SELECT day_of_week,start_time,end_time,is_working FROM schedule ORDER BY day_of_week",
        (),
    )
    base = {int(r["day_of_week"]): r for r in rows} if rows else {}
    lines = ["⏱ *Базовый график работы*\n"]
    for dow in range(7):
        r = base.get(dow)
        if not r:
            lines.append(f"• {_DOW_RU[dow]}: —")
            continue
        is_w = int(r["is_working"] or 0) == 1
        if not is_w:
            lines.append(f"• {_DOW_RU[dow]}: выходной")
        else:
            lines.append(f"• {_DOW_RU[dow]}: {r['start_time']}–{r['end_time']}")
    lines.append("\n✍️ Чтобы изменить: выберите ПН–ПТ/СБ/ВС и отправьте часы в формате *HH:MM-HH:MM* или слово *выходной*.")
    return "\n".join(lines)

def _parse_hours_text(text: str):
    t = (text or "").strip().lower()
    if t in {"выходной", "off", "выходн", "нет"}:
        return {"is_working": 0, "start": None, "end": None}
    m = re.match(r"^\s*(\d{1,2}):(\d{2})\s*[-–]\s*(\d{1,2}):(\d{2})\s*$", t)
    if not m:
        return None
    h1, m1, h2, m2 = map(int, m.groups())
    if not (0 <= h1 <= 23 and 0 <= h2 <= 23 and 0 <= m1 <= 59 and 0 <= m2 <= 59):
        return None
    start = f"{h1:02d}:{m1:02d}"
    end = f"{h2:02d}:{m2:02d}"
    # простая проверка: конец позже начала (лексикографически работает для HH:MM)
    if end <= start:
        return None
    return {"is_working": 1, "start": start, "end": end}


ADMIN_UI_KEY = "admin_ui_msgs"

async def _ui_track(state: FSMContext, msg_id: int):
    try:
        data = await state.get_data()
        ui_msgs = list((data or {}).get(ADMIN_UI_KEY, []) or [])
        ui_msgs.append(msg_id)
        ui_msgs = ui_msgs[-300:]
        await state.update_data(**{ADMIN_UI_KEY: ui_msgs})
    except Exception:
        pass

async def _admin_soft_clear(state: FSMContext):
    """Очищает FSM, но сохраняет служебные данные админки (id сообщений и т.п.),
    чтобы "Закрыть админку" мог удалить всё, что админ открывал в этой сессии.
    """
    try:
        data = await state.get_data()
    except Exception:
        data = {}

    keep = {}
    for k in ("admin_ui_msgs", "admin_records_msgs", "admin_records_header_id", "admin_cal_msg_id", "opened_day_cards"):
        if k in (data or {}):
            keep[k] = data.get(k)

    # Сбрасываем состояние и данные FSM (НО НЕ рекурсией!)
    try:
        await admin_soft_clear(state)
    except Exception:
        # на всякий случай: если clear недоступен/падает
        try:
            await state.set_state(None)
        except Exception:
            pass

    if keep:
        try:
            await state.update_data(**keep)
        except Exception:
            pass



# ===== Адрес / Карта (настройки из БД) =====
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton

class MasterLocation(StatesGroup):
    address = State()
    map_url = State()
    geo = State()

def _extract_first_url(text: str) -> str:
    m = re.search(r"https?://\S+", (text or "").strip())
    return m.group(0) if m else ""

def _is_valid_url(url: str) -> bool:
    return isinstance(url, str) and (url.startswith("http://") or url.startswith("https://"))

def _admin_location_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✏️ Изменить адрес", callback_data="admin:loc:addr")],
        [InlineKeyboardButton(text="🔗 Изменить ссылку на карту", callback_data="admin:loc:map")],
        [InlineKeyboardButton(text="📍 Установить геометку", callback_data="admin:loc:geo")],
            ])

async def _render_admin_location(message: Message, db: Database, config: Config, state: FSMContext | None = None) -> None:
    addr = (await db.get_setting("master_address")) or getattr(config, "master_address", "") or ""
    raw_map = (await db.get_setting("master_map_url")) or getattr(config, "master_map_url", "") or ""
    lat = (await db.get_setting("master_lat")) or ""
    lon = (await db.get_setting("master_lon")) or ""

    map_url = _extract_first_url(raw_map) or raw_map
    if not _is_valid_url(map_url):
        map_url = ""

    geo_txt = "✅ задана" if lat and lon else "— не задана"

    text = (
        f"📍 <b>Адрес и карта</b>\n\n"
        f"<b>Адрес:</b>\n{html.escape(addr or '—')}\n\n"
        f"<b>Ссылка на карту:</b>\n{html.escape(map_url or '—')}\n\n"
        f"<b>Геометка:</b> {geo_txt}"
    )
    m = await admin_answer(message, state, text, parse_mode="HTML", reply_markup=_admin_location_kb())
    if state is not None:
        await _ui_track(state, m.message_id)

# Вход по reply-кнопке (ловим разные варианты текста)
@router.message(F.text.in_({"📍 Адрес/Карта", "📍 Адрес/карта", "📍 Адрес и карта", "📍 Адрес\карта"}))
async def admin_location_entry(message: Message, state: FSMContext, db: Database, config: Config):
    if not is_admin(message.from_user.id, config):
        return
    await _admin_soft_clear(state)
    await _render_admin_location(message, db, config, state)

@router.callback_query(F.data == "admin:loc:addr")
async def admin_loc_edit_addr(cb: CallbackQuery, state: FSMContext, config: Config):
    if not is_admin(cb.from_user.id, config):
        await cb.answer("Нет доступа", show_alert=True)
        return
    await state.set_state(MasterLocation.address)
    await cb.message.edit_text("✏️ Отправьте <b>новый адрес</b> одним сообщением.", parse_mode="HTML")
    await cb.answer()

@router.callback_query(F.data == "admin:loc:map")
async def admin_loc_edit_map(cb: CallbackQuery, state: FSMContext, config: Config):
    if not is_admin(cb.from_user.id, config):
        await cb.answer("Нет доступа", show_alert=True)
        return
    await state.set_state(MasterLocation.map_url)
    await cb.message.edit_text(
        "🔗 Отправьте <b>ссылку на карту</b> (начинается с https://).\n"
        "Можно вставить строкой: <i>адрес + ссылка</i> — я возьму только ссылку.\n"
        "Чтобы убрать карту — отправьте <code>-</code>",
        parse_mode="HTML",
    )
    await cb.answer()

@router.callback_query(F.data == "admin:loc:geo")
async def admin_loc_edit_geo(cb: CallbackQuery, state: FSMContext, config: Config):
    if not is_admin(cb.from_user.id, config):
        await cb.answer("Нет доступа", show_alert=True)
        return
    await state.set_state(MasterLocation.geo)
    await cb.message.edit_text(
        "📍 Отправьте геометку (скрепка → Геопозиция)\n"
        "или координаты: <code>55.7558, 37.6173</code>",
        parse_mode="HTML",
    )
    await cb.answer()

@router.callback_query(F.data == "admin:loc:back")
async def admin_loc_back(cb: CallbackQuery, state: FSMContext, db: Database, config: Config):
    await _admin_soft_clear(state)
    try:
        await cb.message.delete()
    except Exception:
        pass
    await cb.answer()
    await _render_admin_location(cb.message, db, config, state)

@router.message(MasterLocation.address)
async def admin_loc_save_addr(message: Message, state: FSMContext, db: Database, config: Config):
    if not is_admin(message.from_user.id, config):
        return
    addr = (message.text or "").strip()
    if not addr:
        await admin_answer(message, state, "Адрес пустой. Отправьте адрес текстом.")
        return

    # если в адресе есть ссылка — вынесем её в поле карты, если карта пустая
    url = _extract_first_url(addr)
    if url:
        addr = addr.replace(url, "").strip()
        cur_map = (await db.get_setting("master_map_url")) or ""
        if not cur_map:
            await db.set_setting("master_map_url", url)

    await db.set_setting("master_address", addr)
    await _admin_soft_clear(state)
    await admin_answer(message, state, "✅ Адрес обновлён.")
    await _render_admin_location(message, db, config, state)

@router.message(MasterLocation.map_url)
async def admin_loc_save_map(message: Message, state: FSMContext, db: Database, config: Config):
    if not is_admin(message.from_user.id, config):
        return

    val = (message.text or "").strip()
    if val in {"-", "—"}:
        map_url = ""
    else:
        map_url = _extract_first_url(val)
        if not map_url:
            await admin_answer(message, state, "⚠️ Не нашёл ссылку. Пришлите URL, начинающийся с https://")
            return

    await db.set_setting("master_map_url", map_url)
    await _admin_soft_clear(state)
    await admin_answer(message, state, "✅ Ссылка на карту обновлена.")
    await _render_admin_location(message, db, config, state)

@router.message(MasterLocation.geo)
async def admin_loc_save_geo(message: Message, state: FSMContext, db: Database, config: Config):
    if not is_admin(message.from_user.id, config):
        return

    lat = lon = None
    if message.location:
        lat = message.location.latitude
        lon = message.location.longitude
    else:
        raw = (message.text or "").strip()
        mm = re.match(r"^\s*([+-]?\d+(?:\.\d+)?)\s*,\s*([+-]?\d+(?:\.\d+)?)\s*$", raw)
        if mm:
            lat = float(mm.group(1))
            lon = float(mm.group(2))

    if lat is None or lon is None:
        await admin_answer(message, state, "Не понял. Отправьте Location или координаты `55.7558, 37.6173`.")
        return

    await db.set_setting("master_lat", str(lat))
    await db.set_setting("master_lon", str(lon))
    await _admin_soft_clear(state)
    await admin_answer(message, state, "✅ Геометка сохранена.")
    await _render_admin_location(message, db, config, state)
# ===== /Адрес / Карта =====


CANCEL_REASON_TEXT = {
    "client": "Клиент попросил отменить",
    "sick": "Мастер заболел",
    "force": "Форс-мажор",
    "other": "Другая причина",
}

def is_admin(user_id: int, config: Config) -> bool:
    return user_id in getattr(config, "admin_ids", [])

def _esc(v) -> str:
    return html.escape(str(v)) if v is not None else "-"

def _rget(row, key: str, default=None):
    """Safe getter for sqlite3.Row or dict-like rows."""
    if row is None:
        return default
    try:
        if hasattr(row, "keys"):
            ks = row.keys()
            return row[key] if key in ks else default
        # dict-like
        return _rget(row, key, default)
    except Exception:
        try:
            return _rget(row, key, default)
        except Exception:
            return default

def _appt_card(row: dict) -> str:
    sdt = iso_to_dt(row["start_dt"])
    return (
        f"📌 Запись #{row['id']}\n"
        f"🗓 {sdt:%d.%m.%Y}  ⏰ {sdt:%H:%M}\n"
        f"💅 {_esc(_rget(row, 'service_name','-'))} • {int(_rget(row, 'price',0))}₽\n"
        f"👤 {_esc(_rget(row, 'full_name') or '-')}\n"
        f"📞 {_esc(_rget(row, 'phone') or '-') }\n"
        f"Статус: {_esc(_rget(row, 'status','-'))}"
    )

async def _fetch_period(db: Database, days: int) -> list[dict]:
    today = dt.date.today()
    d1 = today
    d2 = today + dt.timedelta(days=days-1)
    start_iso = f"{d1:%Y-%m-%d} 00:00"
    end_iso = f"{d2:%Y-%m-%d} 23:59"
    rows = await db.fetchall(
        """SELECT a.id,a.start_dt,a.status,
                  u.telegram_id,u.full_name,u.phone,
                  s.name as service_name,s.price
           FROM appointments a
           JOIN users u ON u.id=a.user_id
           JOIN services s ON s.id=a.service_id
           WHERE a.start_dt BETWEEN ? AND ?
           ORDER BY a.start_dt""",
        (start_iso, end_iso),
    )
    return [dict(r) for r in rows]


async def _fetch_month_marked_days(db: Database, year: int, month: int) -> set[int]:
    """Return set of day numbers that have at least one active appointment in the month."""
    start = dt.date(year, month, 1)
    if month == 12:
        end = dt.date(year + 1, 1, 1) - dt.timedelta(days=1)
    else:
        end = dt.date(year, month + 1, 1) - dt.timedelta(days=1)
    start_iso = f"{start:%Y-%m-%d} 00:00"
    end_iso = f"{end:%Y-%m-%d} 23:59"
    rows = await db.fetchall(
        """SELECT DISTINCT substr(a.start_dt, 9, 2) AS d
           FROM appointments a
           WHERE a.status IN ('pending','confirmed')
             AND a.start_dt BETWEEN ? AND ?""",
        (start_iso, end_iso),
    )
    out: set[int] = set()
    for r in rows:
        try:
            out.add(int(r["d"]))
        except Exception:
            pass
    return out



async def _fetch_month_count(db: Database, year: int, month: int) -> int:
    """Count active (pending/confirmed) appointments in a month."""
    start = dt.date(year, month, 1)
    if month == 12:
        end = dt.date(year + 1, 1, 1) - dt.timedelta(days=1)
    else:
        end = dt.date(year, month + 1, 1) - dt.timedelta(days=1)
    start_iso = f"{start:%Y-%m-%d} 00:00"
    end_iso = f"{end:%Y-%m-%d} 23:59"
    row = await db.fetchone(
        """SELECT COUNT(*) as c
           FROM appointments a
           WHERE a.status IN ('pending','confirmed')
             AND a.start_dt BETWEEN ? AND ?""",
        (start_iso, end_iso),
    )
    try:
        return int(row["c"])
    except Exception:
        return 0

async def _ensure_schedule_overrides_tables(db: Database) -> None:
    # Таблица schedule_overrides используется и в booking_service.ensure_seed_data,
    # но админка может зайти в раздел раньше — страхуемся.
    await db.execute(
        """
        CREATE TABLE IF NOT EXISTS schedule_overrides (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            date TEXT UNIQUE,
            start_time TEXT,
            end_time TEXT,
            is_working INTEGER NOT NULL DEFAULT 1
        )
        """
    )


async def _fetch_month_closed_days(db: Database, year: int, month: int) -> set[int]:
    """Дни месяца, которые явно закрыты (schedule_overrides.is_working=0)."""
    await _ensure_schedule_overrides_tables(db)

    start = dt.date(year, month, 1)
    if month == 12:
        end = dt.date(year + 1, 1, 1) - dt.timedelta(days=1)
    else:
        end = dt.date(year, month + 1, 1) - dt.timedelta(days=1)

    rows = await db.fetchall(
        """SELECT substr(date, 9, 2) AS d
           FROM schedule_overrides
           WHERE is_working=0 AND date BETWEEN ? AND ?""",
        (start.isoformat(), end.isoformat()),
    )
    out: set[int] = set()
    for r in rows:
        try:
            out.add(int(r["d"]))
        except Exception:
            pass
    return out


async def _render_timeoff_calendar(
    *,
    message: Message | CallbackQuery,
    db: Database,
    year: int,
    month: int,
    state: FSMContext,
    edit: bool = True,
) -> None:
    """Рендерит календарь выходных/отпуска.

    - edit=True: пытаемся редактировать существующее сообщение (если помним msg_id)
    - edit=False: всегда отправляет новое сообщение
    """
    closed = await _fetch_month_closed_days(db, year, month)
    opened = await _fetch_month_open_days(db, year, month)

    text = (
        "🏖 *Выходные / Отпуск*\n\n"
        "Нажмите на дату — переключим статус за 1 клик:\n"
        "• обычный день → 🏖 закрыть\n"
        "• 🏖 закрытый → 💼 открыть (разовый рабочий день)\n"
        "• 💼 открытый → вернуть по умолчанию\n\n"
        "Закрытые дни помечены 🏖 и недоступны для записи клиентов."
    )

    # сообщение-«контейнер» для календаря
    data = {}
    try:
        data = await state.get_data()
    except Exception:
        data = {}

    msg_id = data.get("admin_timeoff_msg_id")
    chat_id = message.message.chat.id if isinstance(message, CallbackQuery) else message.chat.id
    bot = message.bot

    kb = admin_timeoff_calendar_kb(year, month, closed, opened)

    if edit and isinstance(msg_id, int):
        try:
            await bot.edit_message_text(
                chat_id=chat_id,
                message_id=msg_id,
                text=text,
                reply_markup=kb,
                parse_mode="Markdown",
            )
            return
        except Exception:
            pass

    # отправляем новое
    if isinstance(message, CallbackQuery):
        msg = await message.message.answer(text, reply_markup=kb, parse_mode="Markdown")
    else:
        msg = await admin_answer(message, state, text, reply_markup=kb, parse_mode="Markdown")

    # запоминаем id для дальнейших редактирований/очистки
    try:
        await state.update_data(admin_timeoff_msg_id=msg.message_id)
        # чтобы общий admin_close тоже удалил это сообщение
        ui_msgs = list((data or {}).get("admin_ui_msgs", []) or [])
        ui_msgs.append(msg.message_id)
        await state.update_data(admin_ui_msgs=ui_msgs)
    except Exception:
        pass

async def _fetch_day(db: Database, day: dt.date) -> list[dict]:
    start_iso = f"{day:%Y-%m-%d} 00:00"
    end_iso = f"{day:%Y-%m-%d} 23:59"
    rows = await db.fetchall(
        """SELECT a.id,a.start_dt,a.status,
                  u.telegram_id,u.full_name,u.phone,
                  s.name as service_name,s.price
           FROM appointments a
           JOIN users u ON u.id=a.user_id
           JOIN services s ON s.id=a.service_id
           WHERE a.start_dt BETWEEN ? AND ?
           ORDER BY a.start_dt""",
        (start_iso, end_iso),
    )
    return [dict(r) for r in rows]


async def _cleanup_admin_records_cards(cb: CallbackQuery, state: FSMContext):
    """Legacy no-op: previously we sent separate "cards" messages.

    Now the records list is rendered under the calendar in the SAME message,
    so there is nothing to clean.
    """
    return



async def _render_day_records(cb: CallbackQuery, db: Database, day: dt.date, state: FSMContext, page: int = 0):
    """Render appointment cards for a specific day with pagination (25 cards per page)."""
    await _cleanup_admin_records_cards(cb, state)
    rows = await _fetch_day(db, day)

    day_iso = f"{day:%Y-%m-%d}"
    total = len(rows)
    title = f"📅 Записи на {day:%d.%m.%Y}"
    pages = (total + 24) // 25 if total else 1
    page = max(0, min(page, pages - 1))

    summary = (
        f"{title}\n"
        f"Всего записей: {total}\n"
        + (f"Страница: {page+1}/{pages}\n\n" if total > 25 else "\n")
        + "Ниже — карточки записей с кнопками действий."
    )

    try:
        await cb.message.edit_text(summary, reply_markup=admin_records_day_header_kb(day_iso, page, pages))
    except TelegramBadRequest as e:
        if "message is not modified" not in str(e):
            raise

    msg_ids: list[int] = []
    if not rows:
        # nothing else to send
        if state is not None:
            try:
                await state.update_data(admin_records_msgs=msg_ids)
            except Exception:
                pass
        return

    start = page * 25
    end = start + 25
    for row in rows[start:end]:
        msg = await admin_answer(cb.message, state, 
            _appt_card(row),
            reply_markup=admin_appt_actions_kb(int(row["id"]), _rget(row, "status", "-"))
        )
        msg_ids.append(msg.message_id)

    if total > 25:
        # navigation message below cards
        nav = await admin_answer(cb.message, state, 
            f"Навигация: страница {page+1}/{pages}",
            reply_markup=admin_records_day_pager_kb(day_iso, page, pages),
        )
        msg_ids.append(nav.message_id)

    if state is not None:
        try:
            await state.update_data(admin_records_msgs=msg_ids)
        except Exception:
            pass




async def _fetch_month_open_days(db: Database, year: int, month: int) -> set[int]:
    """Дни месяца, которые явно открыты (schedule_overrides.is_working=1)."""
    await _ensure_schedule_overrides_tables(db)

    start = dt.date(year, month, 1)
    if month == 12:
        end = dt.date(year + 1, 1, 1) - dt.timedelta(days=1)
    else:
        end = dt.date(year, month + 1, 1) - dt.timedelta(days=1)

    rows = await db.fetchall(
        """SELECT substr(date, 9, 2) AS d
           FROM schedule_overrides
           WHERE is_working=1 AND date BETWEEN ? AND ?""",
        (start.isoformat(), end.isoformat()),
    )
    out: set[int] = set()
    for r in rows:
        try:
            out.add(int(r["d"]))
        except Exception:
            pass
    return out

def _fmt_appt_line(row: dict, idx: int) -> str:
    """Compact one-line representation for embedding under the calendar."""
    sdt = iso_to_dt(row["start_dt"])
    service = _esc(_rget(row, "service_name") or "-")
    name = _esc(_rget(row, "full_name") or "-")
    price = _rget(row, "price")
    price_part = f" • {int(price)}₽" if price is not None else ""
    # Без нумерации и без "Запись #..." — выглядит чище под календарём
    return f"• ⏰ {sdt:%H:%M} — {service}{price_part} — {name}"


async def _render_calendar_view(
    cb: CallbackQuery,
    db: Database,
    year: int,
    month: int,
    selected_day: dt.date | None,
    state: FSMContext,
    page: int = 0,
):
    """Render calendar and (optionally) day records in the SAME message.

    Requirement: when user picks another day, replace the list below (edit the same message).
    """
    marked = await _fetch_month_marked_days(db, year, month)
    month_count = await _fetch_month_count(db, year, month)

    selected_day_iso = None
    rows: list[dict] = []
    total = 0
    pages = 1

    if selected_day is not None:
        selected_day_iso = f"{selected_day:%Y-%m-%d}"
        rows = await _fetch_day(db, selected_day)
        total = len(rows)
        pages = max(1, (total + 25 - 1) // 25)
        page = max(0, min(page, pages - 1))

    # Persist selection in FSM so month navigation can keep it
    try:
        await state.update_data(admin_cal_selected_day=selected_day_iso, admin_cal_page=page, admin_cal_msg_id=cb.message.message_id, admin_cal_chat_id=cb.message.chat.id)
    except Exception:
        pass

    # Build message text
    header = "📋 Записи"
    if selected_day is None:
        body = "Выберите дату в календаре ниже. Дни с записями отмечены точкой •"
        text = f"{header}\n\n{body}"
    else:
        title = f"{header} на {selected_day:%d.%m.%Y}"
        if total == 0:
            text = f"{title}\nВсего записей: 0\n\nНа выбранную дату записей нет."
        else:
            start = page * 25
            end = start + 25
            lines = [_fmt_appt_line(r, i) for i, r in enumerate(rows[start:end], start=start + 1)]
            pager = f"\n\nСтраница {page+1}/{pages}" if pages > 1 else ""
            text = f"{title}\nВсего записей: {total}{pager}\n\n" + "\n".join(lines)

    # Inline keyboard: calendar + optional pager + quick buttons
    kb = admin_calendar_kb(
        year,
        month,
        marked,
        month_count=month_count,
        selected_day_iso=selected_day_iso,
        page=page,
        pages=pages,
        show_open_cards=(total > 0),
    )
    try:
        await cb.message.edit_text(text, reply_markup=kb)
    except TelegramBadRequest as e:
        if "message is not modified" not in str(e):
            raise

async def _render_period(cb: CallbackQuery, db: Database, scope: str, state: FSMContext):
    if state is not None:
        # Чистим предыдущие сообщения со списком записей, чтобы не было дублей
        bot = cb.bot
        chat_id = cb.message.chat.id
        try:
            data = await state.get_data()
            old_ids = [int(x) for x in (data.get('admin_records_msgs', []) or []) if str(x).isdigit() and int(x) > 0]
            if old_ids:
                import asyncio
                await asyncio.gather(
                    *[bot.delete_message(chat_id=chat_id, message_id=mid) for mid in old_ids],
                    return_exceptions=True,
                )
            await state.update_data(admin_records_msgs=[])
        except Exception:
            pass

        days = {"today": 1, "week": 7, "month": 30}[scope]
        rows = await _fetch_period(db, days=days)

        title = {"today":"📅 Записи на сегодня", "week":"🗓 Записи на неделю", "month":"📆 Записи на месяц"}[scope]
        summary = f"{title}\nВсего: {len(rows)}\n\nНиже — карточки записей с кнопками действий."
        try:
            await cb.message.edit_text(summary, reply_markup=admin_records_header_kb(scope))
        except TelegramBadRequest as e:
            if "message is not modified" not in str(e):
                raise

    if not rows:
        await cb.answer("Записей нет")
        return

    for row in rows[:25]:
        await admin_answer(cb.message, state, 
            _appt_card(row),
            reply_markup=admin_appt_actions_kb(int(row["id"]), _rget(row, "status","-"))
        )

    if len(rows) > 25:
        await admin_answer(cb.message, state, f"Показано 25 из {len(rows)} записей. (Пагинацию добавим позже.)")
    await cb.answer()

@router.message(F.text == "/admin")
async def admin_entry(message: Message, config: Config, state: FSMContext):
    if not is_admin(message.from_user.id, config):
        return await admin_answer(message, state, "Доступ запрещен.")
    await admin_answer(message, state, "📊 Админ-панель открыта.", reply_markup=admin_reply_menu())

@router.callback_query(F.data == "admin:back")
async def admin_back(cb: CallbackQuery, config: Config):
    if not is_admin(cb.from_user.id, config):
        return await cb.answer("Нет доступа", show_alert=True)
    try:
        await cb.message.edit_text("📊 УПРАВЛЕНИЕ:", reply_markup=admin_menu())
    except TelegramBadRequest as e:
        if "message is not modified" not in str(e):
            raise
    await cb.answer()


@router.callback_query(F.data == "admin:records")
async def admin_records_root(cb: CallbackQuery, config: Config, db: Database, state: FSMContext):
    if not is_admin(cb.from_user.id, config):
        return await cb.answer("Нет доступа", show_alert=True)

    # Show calendar and load day list below it in the SAME message.
    today = dt.date.today()
    await _render_calendar_view(cb, db, today.year, today.month, selected_day=today, state=state, page=0)
    await cb.answer()


@router.callback_query(F.data.startswith("admin:calnav:"))
async def admin_calendar_nav(cb: CallbackQuery, config: Config, db: Database, state: FSMContext):
    if not is_admin(cb.from_user.id, config):
        return await cb.answer("Нет доступа", show_alert=True)

    # admin:calnav:YYYY-MM:prev|next
    parts = cb.data.split(":")
    ym = parts[2]
    direction = parts[3] if len(parts) > 3 else "next"
    y, m = map(int, ym.split("-"))

    if direction == "prev":
        if m == 1:
            y -= 1
            m = 12
        else:
            m -= 1
    else:
        if m == 12:
            y += 1
            m = 1
        else:
            m += 1

    # Keep previously selected day if it belongs to the new month, otherwise do not auto-select.
    selected_day: dt.date | None = None
    page = 0
    try:
        st = await state.get_data()
        sel_iso = st.get("admin_cal_selected_day")
        page = int(st.get("admin_cal_page") or 0)
        if sel_iso:
            sy, sm, sd = map(int, sel_iso.split("-"))
            if sy == y and sm == m:
                selected_day = dt.date(sy, sm, sd)
            else:
                selected_day = None
                page = 0
    except Exception:
        selected_day = None
        page = 0

    await _render_calendar_view(cb, db, y, m, selected_day=selected_day, state=state, page=page)
    await cb.answer()



@router.callback_query(F.data.startswith("admin:calday:"))
async def admin_calendar_day(cb: CallbackQuery, config: Config, db: Database, state: FSMContext):
    if not is_admin(cb.from_user.id, config):
        return await cb.answer("Нет доступа", show_alert=True)

    # admin:calday:YYYY-MM-DD
    parts = cb.data.split(":")
    day_iso = parts[2]
    y, m, d = map(int, day_iso.split("-"))
    day = dt.date(y, m, d)

    await _render_calendar_view(cb, db, y, m, selected_day=day, state=state, page=0)
    await cb.answer()


@router.callback_query(F.data.startswith("admin:calquick:"))
async def admin_calendar_quick(cb: CallbackQuery, config: Config, db: Database, state: FSMContext):
    if not is_admin(cb.from_user.id, config):
        return await cb.answer("Нет доступа", show_alert=True)

    # admin:calquick:today|tomorrow
    which = cb.data.split(":")[2]
    today = dt.date.today()
    day = today if which == "today" else (today + dt.timedelta(days=1))

    await _render_calendar_view(cb, db, day.year, day.month, selected_day=day, state=state, page=0)
    await cb.answer()


@router.callback_query(F.data.startswith("admin:calpage:"))
async def admin_calendar_page(cb: CallbackQuery, config: Config, db: Database, state: FSMContext):
    if not is_admin(cb.from_user.id, config):
        return await cb.answer("Нет доступа", show_alert=True)

    # admin:calpage:YYYY-MM-DD:page
    parts = cb.data.split(":")
    day_iso = parts[2]
    page = int(parts[3]) if len(parts) > 3 and parts[3].isdigit() else 0

    y, m, d = map(int, day_iso.split("-"))
    day = dt.date(y, m, d)

    await _render_calendar_view(cb, db, day.year, day.month, selected_day=day, state=state, page=page)
    await cb.answer()


@router.callback_query(F.data.startswith("admin:calcards:"))
async def admin_calendar_open_cards(cb: CallbackQuery, config: Config, db: Database, state: FSMContext):
    """Open full appointment cards for the selected day (with action buttons).

    This sends separate messages (cards) below, but keeps the calendar message intact.
    """
    if not is_admin(cb.from_user.id, config):
        return await cb.answer("Нет доступа", show_alert=True)

    parts = cb.data.split(":")
    day_iso = parts[2]
    page = int(parts[3]) if len(parts) > 3 and parts[3].isdigit() else 0

    await cb.answer()
    await _send_day_cards(cb, db, day_iso=day_iso, page=page, state=state)


@router.callback_query(F.data.startswith("admin:calhide:"))
async def admin_calendar_hide_cards(cb: CallbackQuery, config: Config, state: FSMContext):
    """Delete previously sent appointment card messages to keep chat clean."""
    if not is_admin(cb.from_user.id, config):
        return await cb.answer("Нет доступа", show_alert=True)

    await cb.answer()
    await _delete_opened_day_cards(cb.bot, cb.message.chat.id, state)


async def _delete_opened_day_cards(bot, chat_id: int, state: FSMContext):
    data = await state.get_data()
    msg_ids = data.get("admin_day_card_msg_ids") or []
    ctrl_id = data.get("admin_day_cards_ctrl_id")
    # Delete cards
    for mid in msg_ids:
        try:
            await bot.delete_message(chat_id, mid)
        except Exception:
            pass
    # Delete control message too
    if ctrl_id:
        try:
            await bot.delete_message(chat_id, int(ctrl_id))
        except Exception:
            pass
    await state.update_data(admin_day_card_msg_ids=[], admin_day_cards_ctrl_id=None, admin_day_cards_day=None)


async def _send_day_cards(cb: CallbackQuery, db: Database, day_iso: str, page: int, state: FSMContext):
    """Send appointment cards for a given day (paged) and a control message with 'Hide cards'."""

    # Remove previously opened cards (if any) to avoid duplicates
    await _delete_opened_day_cards(cb.bot, cb.message.chat.id, state)

    per_page = 10
    rows_all = await db.fetchall(
        """SELECT a.id, a.start_dt, a.status,
                  u.full_name, u.phone,
                  s.name AS service_name, s.price
           FROM appointments a
           JOIN users u ON u.id=a.user_id
           JOIN services s ON s.id=a.service_id
           WHERE a.start_dt LIKE ?
           ORDER BY a.start_dt ASC""",
        (f"{day_iso}%",),
    )
    total = len(rows_all)
    if total == 0:
        # no cards to send
        await admin_answer(cb.message, state, "На выбранную дату записей нет.")
        return

    pages = max(1, (total + per_page - 1) // per_page)
    page = max(0, min(page, pages - 1))

    start = page * per_page
    chunk = rows_all[start:start + per_page]

    sent_ids: list[int] = []
    for row in chunk:
        # Parse time
        start_dt = row["start_dt"]
        tm = ""
        try:
            if isinstance(start_dt, str):
                dt_obj = dt.datetime.fromisoformat(start_dt)
                tm = dt_obj.strftime("%H:%M")
            else:
                tm = str(start_dt)
        except Exception:
            tm = str(start_dt)[11:16] if isinstance(start_dt, str) and len(start_dt) >= 16 else str(start_dt)

        status = row["status"] or "pending"
        status_ru = {
            "pending": "⏳ ожидает",
            "confirmed": "✅ подтверждена",
            "done": "🏁 выполнена",
            "noshow": "🚫 неявка",
            "cancelled": "❌ отменена",
        }.get(status, status)

        price = row["price"]
        price_txt = f"{price}₽" if price is not None and str(price) != "" else ""

        text = (
            f"🗓 <b>{day_iso}</b>  ⏰ <b>{tm}</b>\n"
            f"👤 <b>{_esc(row['full_name'] or 'Клиент')}</b>"
        )
        if _rget(row, "phone"):
            text += f"  📞 <code>{_esc(row['phone'])}</code>"
        text += (
            f"\n💅 <b>{_esc(row['service_name'] or 'Услуга')}</b> {price_txt}\n"
            f"Статус: {status_ru}"
        )

        msg = await admin_answer(cb.message, state, text, reply_markup=admin_appt_actions_kb(int(row["id"]), status))
        sent_ids.append(msg.message_id)

        # small delay to keep Telegram happy
        await asyncio.sleep(0.03)

    ctrl = await admin_answer(cb.message, state, 
        f"🧾 Карточки за {day_iso}: показано {len(chunk)} из {total}.",
        reply_markup=admin_day_cards_control_kb(day_iso, page, pages, has_cards=True),
    )

    await state.update_data(
        admin_day_card_msg_ids=sent_ids,
        admin_day_cards_ctrl_id=ctrl.message_id,
        admin_day_cards_day=day_iso,
    )


@router.callback_query(F.data.startswith("admin:rec:"))
async def admin_records_scope(cb: CallbackQuery, config: Config, db: Database, state: FSMContext):
    if not is_admin(cb.from_user.id, config):
        return await cb.answer("Нет доступа", show_alert=True)

    parts = cb.data.split(":")
    if parts[2] in ("today","week","month"):
        await _render_period(cb, db, parts[2], state=state)
        return

    if parts[2] == "refresh" and len(parts) >= 4:
        scope = parts[3]
        if scope in ("today","week","month"):
            await _render_period(cb, db, scope, state=state)
            return

    await cb.answer()

# =========================
# Appointment actions
# =========================

@router.callback_query(F.data.startswith("adm:confirm:"))
async def adm_confirm(cb: CallbackQuery, config: Config, db: Database):
    if not is_admin(cb.from_user.id, config):
        return await cb.answer("Нет доступа", show_alert=True)

    appt_id = int(cb.data.split(":")[2])
    row = await db.fetchone(
        """SELECT a.id, a.user_id, a.start_dt, a.status,
                  u.telegram_id, u.full_name, u.phone,
                  s.name as service_name, s.duration_min, s.price
           FROM appointments a
           JOIN users u ON u.id=a.user_id
           JOIN services s ON s.id=a.service_id
           WHERE a.id=?""",
        (appt_id,),
    )
    if not row or row["status"] != "pending":
        return await cb.answer("Нельзя подтвердить", show_alert=True)

    await db.execute("UPDATE appointments SET status='confirmed' WHERE id=?", (appt_id,))
    # Перестраховка: если напоминания уже были (после переноса и т.п.) — пересоздадим.
    await _cancel_client_reminders(db, appt_id)
    await cb.answer("Подтверждено ✅")

    # уведомляем клиента
    try:
        start_dt = row["start_dt"]
        if isinstance(start_dt, str):
            try:
                start_dt_parsed = dt.datetime.fromisoformat(start_dt)
            except Exception:
                start_dt_parsed = None
        else:
            start_dt_parsed = None

        if start_dt_parsed:
            date_s = start_dt_parsed.strftime("%d.%m.%Y")
            time_s = start_dt_parsed.strftime("%H:%M")
        else:
            date_s = "—"
            time_s = "—"

        # Ставим напоминания клиенту (за 24 часа и за 2 часа)
        try:
            if start_dt_parsed:
                addr, map_url = await _get_current_location(db, config)
                await queue_client_reminders(
                    db,
                    appt_id=appt_id,
                    user_id=int(row["user_id"]),
                    start_dt=start_dt_parsed,
                    address=addr,
                    service_name=str(row["service_name"]),
                )
        except Exception:
            pass

        client_id = int(row["telegram_id"]) if row["telegram_id"] is not None else None
        if client_id:
            addr, map_url = await _get_current_location(db, config)
            addr, map_url = await _get_current_location(db, config)
            loc_text, loc_kb = _location_message_html(addr, map_url)
            text = (
                "✅ <b>Мастер подтвердил вашу запись!</b>"
                f"📅 <b>Дата:</b> {date_s}"
                f"⏰ <b>Время:</b> {time_s}"
                f"💅 <b>Услуга:</b> {html.escape(str(row['service_name']))}"
                f"{loc_text}"
            )
            await cb.bot.send_message(
                client_id,
                text,
                parse_mode="HTML",
                disable_web_page_preview=True,
                reply_markup=loc_kb,
            )

    except Exception:
        pass

    # убираем служебное сообщение у админа (чтобы не висело после подтверждения)
    try:
        await cb.message.delete()
    except Exception:
        pass

@router.callback_query(F.data.startswith("adm:move_ok:"))
async def adm_move_ok(cb: CallbackQuery, config: Config, db: Database):
    if not is_admin(cb.from_user.id, config):
        return await cb.answer("Нет доступа", show_alert=True)

    req_id = int(cb.data.split(":")[2])
    req = await db.fetchone(
        """SELECT mr.id, mr.appt_id, mr.user_id, mr.new_start_dt, mr.status, mr.client_msg_id,
                  a.start_dt as old_start_dt, a.status as appt_status,
                  u.telegram_id, u.full_name, u.phone,
                  s.name as service_name, s.price, s.duration_min
           FROM move_requests mr
           JOIN appointments a ON a.id=mr.appt_id
           JOIN users u ON u.id=a.user_id
           JOIN services s ON s.id=a.service_id
           WHERE mr.id=?""",
        (req_id,)
    )
    if not req or req["status"] != "pending":
        return await cb.answer("Запрос не найден/уже обработан.", show_alert=True)

    new_dt = req["new_start_dt"]
    old_dt = req["old_start_dt"]

    # Пересчитаем end_dt по длительности
    try:
        new_start = dt.datetime.fromisoformat(new_dt) if isinstance(new_dt, str) else None
    except Exception:
        new_start = None
    if not new_start:
        try:
            new_start = dt.datetime.strptime(str(new_dt), "%Y-%m-%d %H:%M")
        except Exception:
            return await cb.answer("Некорректная дата в запросе.", show_alert=True)

    dur = int(req["duration_min"] or 0)
    new_end = new_start + dt.timedelta(minutes=dur)

    # Проверим, что слот всё ещё свободен
    day = new_start.date()
    busy = await db.fetchall(
        """SELECT start_dt, end_dt FROM appointments
           WHERE status IN ('pending','confirmed')
             AND date(start_dt)=date(?)
             AND id<>?""",
        (new_start.strftime("%Y-%m-%d"), req["appt_id"])
    )
    # простая проверка пересечений
    ok = True
    for b in busy:
        try:
            b1 = dt.datetime.fromisoformat(b["start_dt"])
        except Exception:
            b1 = dt.datetime.strptime(b["start_dt"], "%Y-%m-%d %H:%M")
        try:
            b2 = dt.datetime.fromisoformat(b["end_dt"])
        except Exception:
            b2 = dt.datetime.strptime(b["end_dt"], "%Y-%m-%d %H:%M")
        if not (new_end <= b1 or new_start >= b2):
            ok = False
            break
    if not ok:
        await db.execute("UPDATE move_requests SET status='declined', decided_at=datetime('now') WHERE id=?", (req_id,))
        try:
            await cb.message.edit_text("❌ Перенос отклонён: слот уже занят.")
        except Exception:
            pass
        # уведомим клиента
        try:
            if req["telegram_id"]:
                await cb.bot.send_message(
                    int(req["telegram_id"]),
                    "❌ Перенос отклонён: выбранное время уже занято. Выберите другое в личном кабинете."
                )
        except Exception:
            pass
        # 🧹 удаляем у клиента сообщение 'Запрос на перенос отправлен мастеру' (если сохраняли)
        try:
            cmid = req["client_msg_id"]
            ctid = req["telegram_id"]
            if cmid and ctid:
                await cb.bot.delete_message(chat_id=int(ctid), message_id=int(cmid))
        except Exception:
            pass
        # убираем сообщение у админа
        try:
            await cb.message.delete()
        except Exception:
            pass
        return await cb.answer("Слот занят", show_alert=True)

    await db.execute(
        "UPDATE appointments SET start_dt=?, end_dt=?, reschedule_count=reschedule_count+1 WHERE id=?",
        (new_start.strftime("%Y-%m-%d %H:%M"), new_end.strftime("%Y-%m-%d %H:%M"), req["appt_id"])
    )
    await db.execute("UPDATE move_requests SET status='approved', decided_at=datetime('now') WHERE id=?", (req_id,))

    # Обновляем напоминания клиенту на новое время
    await _cancel_client_reminders(db, int(req["appt_id"]))
    try:
        addr, map_url = await _get_current_location(db, config)
        await queue_client_reminders(
            db,
            appt_id=int(req["appt_id"]),
            user_id=int(req["user_id"]),
            start_dt=new_start,
            address=addr,
            service_name=str(req["service_name"]),
        )
    except Exception:
        pass

    await cb.answer("Перенос подтверждён ✅")

    # уведомим клиента + адрес/карта
    try:
        if req["telegram_id"]:
            client_id = int(req["telegram_id"])
            addr, map_url = await _get_current_location(db, config)
            addr, map_url = await _get_current_location(db, config)
            loc_text, loc_kb = _location_message_html(addr, map_url)
            text = (
                f"✅ <b>Мастер подтвердил перенос записи #{req['appt_id']}</b>"
                f"🗓 <b>Новая дата/время:</b> {new_start:%d.%m.%Y %H:%M}"
                f"💅 <b>Услуга:</b> {html.escape(str(req['service_name']))} · {req['price']}₽"
                f"{loc_text}"
            )
            await cb.bot.send_message(
                client_id,
                text,
                parse_mode="HTML",
                disable_web_page_preview=True,
                reply_markup=loc_kb,
            )
    except Exception:
        pass


    # 🧹 удаляем у клиента сообщение 'Запрос на перенос отправлен мастеру'
    try:
        cmid = req["client_msg_id"]
        ctid = req["telegram_id"]
        if cmid and ctid:
            await cb.bot.delete_message(chat_id=int(ctid), message_id=int(cmid))
    except Exception:
        pass

    # убираем сообщение у админа
    try:
        await cb.message.delete()
    except Exception:
        pass


@router.callback_query(F.data.startswith("adm:move_no:"))
async def adm_move_no(cb: CallbackQuery, config: Config, db: Database):
    if not is_admin(cb.from_user.id, config):
        return await cb.answer("Нет доступа", show_alert=True)

    req_id = int(cb.data.split(":")[2])
    req = await db.fetchone(
        """SELECT mr.id, mr.appt_id, mr.new_start_dt, mr.status,
                  a.start_dt as old_start_dt,
                  u.telegram_id
           FROM move_requests mr
           JOIN appointments a ON a.id=mr.appt_id
           JOIN users u ON u.id=a.user_id
           WHERE mr.id=?""",
        (req_id,)
    )
    if not req or req["status"] != "pending":
        return await cb.answer("Запрос не найден/уже обработан.", show_alert=True)

    await db.execute("UPDATE move_requests SET status='declined', decided_at=datetime('now') WHERE id=?", (req_id,))
    await cb.answer("Отклонено ❌")

    # уведомим клиента
    try:
        if req["telegram_id"]:
            old_dt = iso_to_dt(req["old_start_dt"])
            await cb.bot.send_message(
                int(req["telegram_id"]),
                f"❌ Мастер отклонил перенос записи #{req['appt_id']}.\nТекущая запись остаётся: {old_dt:%d.%m.%Y %H:%M}"
            )
    except Exception:
        pass

    # 🧹 удаляем у клиента сообщение 'Запрос на перенос отправлен мастеру'
    try:
        cmid = req["client_msg_id"]
        ctid = req["telegram_id"]
        if cmid and ctid:
            await cb.bot.delete_message(chat_id=int(ctid), message_id=int(cmid))
    except Exception:
        pass



    try:
        await cb.message.delete()
    except Exception:
        pass


@router.callback_query(F.data.startswith("adm:done:"))
async def adm_done(cb: CallbackQuery, config: Config, db: Database):
    if not is_admin(cb.from_user.id, config):
        return await cb.answer("Нет доступа", show_alert=True)
    appt_id = int(cb.data.split(":")[2])
    await db.execute("UPDATE appointments SET status='completed' WHERE id=?", (appt_id,))
    await cb.answer("Выполнено ✅")

@router.callback_query(F.data.startswith("adm:noshow:"))
async def adm_noshow(cb: CallbackQuery, config: Config, db: Database):
    if not is_admin(cb.from_user.id, config):
        return await cb.answer("Нет доступа", show_alert=True)
    appt_id = int(cb.data.split(":")[2])
    await db.execute("UPDATE appointments SET status='no_show' WHERE id=?", (appt_id,))
    await cb.answer("Неявка 🚫")

@router.callback_query(F.data.startswith("adm:cancel:"))
async def adm_cancel(cb: CallbackQuery, config: Config, db: Database):
    if not is_admin(cb.from_user.id, config):
        return await cb.answer("Нет доступа", show_alert=True)
    appt_id = int(cb.data.split(":")[2])

    row = await db.fetchone(
        """SELECT a.id,a.start_dt,a.status,u.telegram_id,u.full_name,u.phone,
                  s.name as service_name,s.price
           FROM appointments a
           JOIN users u ON u.id=a.user_id
           JOIN services s ON s.id=a.service_id
           WHERE a.id=?""",
        (appt_id,),
    )
    if not row:
        return await cb.answer("Запись не найдена", show_alert=True)

    try:
        await cb.message.edit_text(_appt_card(dict(row)) + "\n\n❓ Причина отмены:", reply_markup=admin_cancel_reason_kb(appt_id))
    except TelegramBadRequest as e:
        if "message is not modified" not in str(e):
            raise
    await cb.answer()

@router.callback_query(F.data.startswith("adm:cancelb:"))
async def adm_cancel_back(cb: CallbackQuery, config: Config, db: Database):
    if not is_admin(cb.from_user.id, config):
        return await cb.answer("Нет доступа", show_alert=True)
    appt_id = int(cb.data.split(":")[2])

    row = await db.fetchone(
        """SELECT a.id,a.start_dt,a.status,u.telegram_id,u.full_name,u.phone,
                  s.name as service_name,s.price
           FROM appointments a
           JOIN users u ON u.id=a.user_id
           JOIN services s ON s.id=a.service_id
           WHERE a.id=?""",
        (appt_id,),
    )
    if not row:
        return await cb.answer("Запись не найдена", show_alert=True)

    r = dict(row)
    try:
        await cb.message.edit_text(_appt_card(r), reply_markup=admin_appt_actions_kb(appt_id, r.get("status","-")))
    except TelegramBadRequest as e:
        if "message is not modified" not in str(e):
            raise
    await cb.answer()

@router.callback_query(F.data.startswith("adm:cancelr:"))
async def adm_cancel_reason(cb: CallbackQuery, config: Config, db: Database):
    if not is_admin(cb.from_user.id, config):
        return await cb.answer("Нет доступа", show_alert=True)

    _, _, appt_id_s, code = cb.data.split(":")
    appt_id = int(appt_id_s)
    reason_text = CANCEL_REASON_TEXT.get(code, "Другая причина")

    row = await db.fetchone(
        """SELECT a.id,a.start_dt,a.status,u.telegram_id,u.full_name,u.phone,
                  s.name as service_name,s.price
           FROM appointments a
           JOIN users u ON u.id=a.user_id
           JOIN services s ON s.id=a.service_id
           WHERE a.id=?""",
        (appt_id,),
    )
    if not row:
        return await cb.answer("Запись не найдена", show_alert=True)

    try:
        await db.execute(
            "UPDATE appointments SET status='cancelled', cancelled_by='master', cancel_reason=? WHERE id=?",
            (code, appt_id),
        )
    except Exception:
        await db.execute("UPDATE appointments SET status='cancelled' WHERE id=?", (appt_id,))

    # убираем отложенные напоминания, чтобы клиент не получал их после отмены
    await _cancel_client_reminders(db, appt_id)

    r = dict(row)
    sdt = iso_to_dt(r["start_dt"])
    try:
        await cb.bot.send_message(
            int(r["telegram_id"]),
            "❌ Запись отменена мастером.\n\n"
            f"Запись #{appt_id}\n"
            f"💅 {_esc(r.get('service_name','-'))} • {int(r.get('price',0))}₽\n"
            f"🗓 {sdt:%d.%m.%Y} ⏰ {sdt:%H:%M}\n"
            f"Причина: {_esc(reason_text)}"
        )
    except Exception:
        pass

    await cb.answer("Отменено ❌")
    try:
        await cb.message.edit_text(_appt_card(r) + f"\n\n❌ Отменено. Причина: {_esc(reason_text)}")
    except TelegramBadRequest:
        pass

# =========================
# Admin "Add appointment" FSM
# =========================

class AdminAdd(StatesGroup):
    client = State()
    service = State()
    date = State()
    time = State()
    confirm = State()


# =========================
# Admin TimeOff / Schedule FSM
# =========================

class AdminTimeOff(StatesGroup):
    # диапазон дат (отпуск/выходные)
    date_from = State()
    date_to = State()
    # операции на одну дату (показать/очистить)
    one_date = State()
    # блокировка окна времени
    block_start = State()
    block_end = State()
    # совместимость: старые имена состояний
    start_time = State()
    end_time = State()
    # изменение часов работы
    work_start = State()
    work_end = State()
    # служебное поле режима (block/work/clear/show)
    mode = State()

@router.callback_query(F.data == "admin:add:start")
async def admin_add_start(cb: CallbackQuery, config: Config, state: FSMContext):
    if not is_admin(cb.from_user.id, config):
        return await cb.answer("Нет доступа", show_alert=True)
    await _admin_soft_clear(state)
    await state.set_state(AdminAdd.client)
    await admin_answer(cb.message, state, "➕ Записать клиента\n\nПришлите Telegram ID клиента (число) или номер телефона.")
    await cb.answer()

@router.callback_query(F.data == "admin:add:cancel")
async def admin_add_cancel(cb: CallbackQuery, state: FSMContext):
    await _admin_soft_clear(state)
    await cb.answer("Отменено")

@router.message(AdminAdd.client)
async def admin_add_client(message: Message, config: Config, db: Database, state: FSMContext):
    if not is_admin(message.from_user.id, config):
        return await admin_answer(message, state, "Доступ запрещен.")

    raw = (message.text or "").strip()
    tg_id = None
    phone = None

    if raw.isdigit():
        tg_id = int(raw)
    else:
        digits = re.sub(r"\D+", "", raw)
        if len(digits) >= 10:
            phone = digits

    if tg_id is None and phone is None:
        return await admin_answer(message, state, "Не понял. Пришли Telegram ID (число) или телефон (10+ цифр).")

    user = None
    if tg_id is not None:
        user = await db.fetchone("SELECT id,telegram_id,full_name,phone FROM users WHERE telegram_id=?", (tg_id,))
        if not user:
            await db.execute("INSERT INTO users(telegram_id, full_name, phone) VALUES(?,?,?)", (tg_id, None, phone))
            user = await db.fetchone("SELECT id,telegram_id,full_name,phone FROM users WHERE telegram_id=?", (tg_id,))
    else:
        user = await db.fetchone("SELECT id,telegram_id,full_name,phone FROM users WHERE phone=?", (phone,))
        if not user:
            await db.execute("INSERT INTO users(telegram_id, full_name, phone) VALUES(?,?,?)", (None, None, phone))
            user = await db.fetchone("SELECT id,telegram_id,full_name,phone FROM users WHERE phone=?", (phone,))

    await state.update_data(user_id=int(user["id"]))
    await state.set_state(AdminAdd.service)

    services = await db.fetchall("SELECT id,name,price,duration_min FROM services WHERE is_active=1 ORDER BY id DESC", ())
    services = [dict(s) for s in services]
    if not services:
        await _admin_soft_clear(state)
        return await admin_answer(message, state, "Нет активных услуг. Добавь услуги в админке.")

    await admin_answer(message, state, "Выберите услугу:", reply_markup=admin_add_services_kb(services))

@router.callback_query(AdminAdd.service, F.data.startswith("admadd:svc:"))
async def admin_add_service(cb: CallbackQuery, db: Database, state: FSMContext):
    svc_id = int(cb.data.split(":")[2])
    svc = await db.fetchone("SELECT id,name,price,duration_min FROM services WHERE id=?", (svc_id,))
    if not svc:
        return await cb.answer("Услуга не найдена", show_alert=True)

    await state.update_data(service_id=int(svc["id"]))
    await state.set_state(AdminAdd.date)
    await admin_answer(cb.message, state, "Введите дату визита в формате ДД.ММ.ГГГГ (например 28.02.2026):")
    await cb.answer()

@router.message(AdminAdd.date)
async def admin_add_date(message: Message, state: FSMContext):
    raw = (message.text or "").strip()
    try:
        d = dt.datetime.strptime(raw, "%d.%m.%Y").date()
    except Exception:
        return await admin_answer(message, state, "Дата не распознана. Формат: ДД.ММ.ГГГГ")

    await state.update_data(date_iso=f"{d:%Y-%m-%d}")
    await state.set_state(AdminAdd.time)
    await admin_answer(message, state, "Введите время в формате ЧЧ:ММ (например 14:30):")

@router.message(AdminAdd.time)
async def admin_add_time(message: Message, state: FSMContext, db: Database):
    raw = (message.text or "").strip()
    try:
        t = dt.datetime.strptime(raw, "%H:%M").time()
    except Exception:
        return await admin_answer(message, state, "Время не распознано. Формат: ЧЧ:ММ")

    data = await state.get_data()
    date_iso = data["date_iso"]
    start_dt = f"{date_iso} {t:%H:%M}"
    await state.update_data(start_dt=start_dt)

    svc = await db.fetchone("SELECT name,price,duration_min FROM services WHERE id=?", (data["service_id"],))
    await state.set_state(AdminAdd.confirm)
    await admin_answer(message, state, 
        "Проверь данные:\n"
        f"🗓 {dt.datetime.strptime(start_dt, '%Y-%m-%d %H:%M'):%d.%m.%Y %H:%M}\n"
        f"💅 {_esc(svc['name'])} • {int(svc['price'])}₽\n\n"
        "Создать запись?",
        reply_markup=admin_add_confirm_kb()
    )

@router.callback_query(AdminAdd.confirm, F.data == "admin:add:confirm")
async def admin_add_confirm(cb: CallbackQuery, config: Config, db: Database, state: FSMContext):
    if not is_admin(cb.from_user.id, config):
        return await cb.answer("Нет доступа", show_alert=True)

    data = await state.get_data()
    user_id = int(data["user_id"])
    service_id = int(data["service_id"])
    start_dt = data["start_dt"]

    # Создаём запись (confirmed). ...
    appt_id = None
    try:
        appt_id = await db.execute(
            "INSERT INTO appointments(user_id, service_id, start_dt, status) VALUES(?,?,?, 'confirmed')",
            (user_id, service_id, start_dt),
        )
    except Exception:
        appt_id = await db.execute(
            "INSERT INTO appointments(user_id, service_id, start_dt) VALUES(?,?,?)",
            (user_id, service_id, start_dt),
        )

    u = await db.fetchone("SELECT telegram_id FROM users WHERE id=?", (user_id,))
    s = await db.fetchone("SELECT name,price FROM services WHERE id=?", (service_id,))
    sdt = dt.datetime.strptime(start_dt, "%Y-%m-%d %H:%M")

    if u and u["telegram_id"]:
        try:
            await cb.bot.send_message(
                int(u["telegram_id"]),
                "✅ Вас записали!\n\n"
                f"🗓 {sdt:%d.%m.%Y} ⏰ {sdt:%H:%M}\n"
                f"💅 {_esc(s['name'])} • {int(s['price'])}₽"
            )
        except Exception:
            pass

    # Ставим напоминания клиенту (за 24 часа и за 2 часа)
    try:
        if appt_id:
            addr, map_url = await _get_current_location(db, config)
            await queue_client_reminders(
                db,
                appt_id=int(appt_id),
                user_id=user_id,
                start_dt=sdt,
                address=addr,
                service_name=str(s["name"]),
            )
    except Exception:
        pass

    await _admin_soft_clear(state)
    await cb.answer("Запись создана ✅")
    await admin_answer(cb.message, state, "✅ Готово! Запись создана.")

@router.callback_query(AdminAdd.confirm, F.data == "admin:add:cancel")
async def admin_add_confirm_cancel(cb: CallbackQuery, state: FSMContext):
    await _admin_soft_clear(state)
    await cb.answer("Отменено")
    await admin_answer(cb.message, state, "❌ Ок, отменил создание записи.")


# =========================
# Reply admin menu handlers
# =========================

@router.message(F.text == "📋 Записи")
async def admin_records_from_reply(message: Message, config: Config, db: Database, state: FSMContext):
    if not is_admin(message.from_user.id, config):
        return
    # Сразу открываем календарь (без промежуточного сообщения/лишних кнопок)
    today = dt.date.today()
    year, month = today.year, today.month

    marked = await _fetch_month_marked_days(db, year, month)
    month_count = await _fetch_month_count(db, year, month)
    rows = await _fetch_day(db, today)
    total = len(rows)
    pages = max(1, (total + 25 - 1) // 25)
    page = 0
    selected_day_iso = f"{today:%Y-%m-%d}"

    try:
        await state.update_data(admin_cal_selected_day=selected_day_iso, admin_cal_page=page, admin_cal_msg_id=cb.message.message_id, admin_cal_chat_id=cb.message.chat.id)
    except Exception:
        pass

    header = "📋 Записи"
    title = f"{header} на {today:%d.%m.%Y}"
    if total == 0:
        text = f"{title}\nВсего записей: 0\n\nНа выбранную дату записей нет."
    else:
        lines = [_fmt_appt_line(r, i) for i, r in enumerate(rows[:25], start=1)]
        pager = f"\n\nСтраница 1/{pages}" if pages > 1 else ""
        text = f"{title}\nВсего записей: {total}{pager}\n\n" + "\n".join(lines)

    kb = admin_calendar_kb(
        year,
        month,
        marked,
        month_count=month_count,
        selected_day_iso=selected_day_iso,
        page=page,
        pages=pages,
        show_open_cards=(total > 0),
    )

    m = await admin_answer(message, state, text, reply_markup=kb)
    await _ui_track(state, m.message_id)


@router.message(F.text == "💰 Услуги")
async def admin_services_from_reply(message: Message, config: Config, state: FSMContext):
    if not is_admin(message.from_user.id, config):
        return
    kb = InlineKeyboardBuilder()
    kb.button(text="Открыть список услуг", callback_data="svc:list")
    kb.button(text="➕ Добавить услугу", callback_data="admin:add_service")
    kb.adjust(1, 1)
    m = await admin_answer(message, state, "💰 Услуги:", reply_markup=kb.as_markup())
    await _ui_track(state, m.message_id)


@router.message(F.text == "📸 Портфолио")
async def admin_portfolio_from_reply(message: Message, config: Config, state: FSMContext):
    if not is_admin(message.from_user.id, config):
        return
    kb = InlineKeyboardBuilder()
    kb.button(text="Открыть портфолио", callback_data="pfadm:start")
    kb.adjust(1)
    m = await admin_answer(message, state, "📸 Портфолио:", reply_markup=kb.as_markup())
    await _ui_track(state, m.message_id)


@router.message(F.text == "🧹 Очистить базу (тест)")
async def admin_wipe_from_reply(message: Message, config: Config, state: FSMContext):
    if not is_admin(message.from_user.id, config):
        return
    text = (
        "⚠️ <b>ВНИМАНИЕ</b>\n\n"
        "Ты собираешься <b>полностью очистить</b> тестовую базу данных.\n"
        "Это действие <b>нельзя отменить</b>."
    )
    await admin_answer(message, state, text, reply_markup=admin_wipe_confirm_kb())



@router.callback_query(F.data == "admin:wipe:no")
async def admin_wipe_cancel(cb: CallbackQuery, config: Config, state: FSMContext):
    if not is_admin(cb.from_user.id, config):
        return await cb.answer("Нет доступа", show_alert=True)
    await cb.answer("Отменено")
    try:
        await cb.message.edit_text("❌ Очистка базы отменена.")
    except Exception:
        await admin_answer(cb.message, state, "❌ Очистка базы отменена.")


@router.callback_query(F.data == "admin:wipe:yes")
async def admin_wipe_yes(cb: CallbackQuery, config: Config, db: Database, state: FSMContext):
    if not is_admin(cb.from_user.id, config):
        return await cb.answer("Нет доступа", show_alert=True)
    await cb.answer()
    try:
        await cb.message.edit_text("🧹 Очищаю базу...")
    except Exception:
        pass
    await db.wipe_database()
    try:
        await admin_answer(cb.message, state, "✅ База очищена и пересоздана.")
    except Exception:
        await admin_answer(cb.message, state, "✅ База очищена и пересоздана.")


@router.message(F.text == "❌ Закрыть админку")
async def admin_close(message: Message, state: FSMContext):
    """Закрыть админ-панель: убрать клавиатуру и удалить служебные сообщения бота."""
    bot = message.bot
    chat_id = message.chat.id

    # 1) удалить открытые карточки дня (если были)
    try:
        await _delete_opened_day_cards(bot, chat_id, state)
    except Exception:
        pass

    # 2) удалить прочие служебные сообщения, id которых мы сохранили в state
    try:
        data = await state.get_data()
    except Exception:
        data = {}

    ids: list[int] = []

    # старые ключи
    for k in ("admin_records_msgs", "admin_ui_msgs"):
        try:
            ids.extend(list(data.get(k, []) or []))
        except Exception:
            pass

    hid = data.get("admin_records_header_id")
    if isinstance(hid, int):
        ids.append(hid)

    # календарь (сообщение с календарем + списком)
    cal_id = data.get("admin_cal_msg_id")
    if cal_id:
        try:
            ids.append(int(cal_id))
        except Exception:
            pass

    # уникализируем и удаляем
    uniq: list[int] = []
    seen = set()
    for mid in ids:
        if isinstance(mid, int) and mid and mid not in seen:
            seen.add(mid)
            uniq.append(mid)

    for mid in reversed(uniq):
        try:
            await bot.delete_message(chat_id=chat_id, message_id=mid)
        except Exception:
            pass

    # очистим state полностью
    await state.clear()

    # убираем админскую ReplyKeyboard и возвращаем главное меню
    await admin_answer(message, state, "✅ Админ-панель закрыта.", reply_markup=ReplyKeyboardRemove())
    await admin_answer(message, state, "Главное меню:", reply_markup=main_menu())


# =============================
# ⏱ График работы (базовый)
# =============================
@router.message(F.text == "⏱ График работы")
async def admin_schedule_menu(message: Message, state: FSMContext, db: Database, config: Config):
    # очищаем режим ввода, если был
    try:
        await admin_soft_clear(state)
    except Exception:
        pass
    text = await _render_schedule_text(db)
    await admin_answer(message, state, text, reply_markup=_schedule_menu_kb())


@router.callback_query(F.data == "admin:schedule:show")
async def admin_schedule_show(cb: CallbackQuery, state: FSMContext, db: Database):
    await cb.answer()
    text = await _render_schedule_text(db)
    await admin_answer(cb.message, state, text, reply_markup=_schedule_menu_kb())


@router.callback_query(F.data.startswith("admin:schedule:set:"))
async def admin_schedule_choose_group(cb: CallbackQuery, state: FSMContext, db: Database):
    await cb.answer()
    group = cb.data.split(":")[-1]  # monfri / sat / sun
    await state.set_state(ScheduleEdit.waiting_value)
    await state.update_data(schedule_group=group)
    if group == "monfri":
        title = "ПН–ПТ"
    elif group == "sat":
        title = "СБ"
    else:
        title = "ВС"
    prompt = (
        f"⏱ *Настройка графика: {title}*\n\n"
        "Отправьте одним сообщением:\n"
        "• *HH:MM-HH:MM* (например 10:00-20:00)\n"
        "или\n"
        "• *выходной*\n\n"
        "Шаг слотов: *30 минут*."
    )
    await admin_answer(cb.message, state, prompt, reply_markup=_schedule_menu_kb())


@router.message(ScheduleEdit.waiting_value)
async def admin_schedule_set_value(message: Message, state: FSMContext, db: Database):
    data = await state.get_data()
    group = data.get("schedule_group")
    parsed = _parse_hours_text(message.text or "")
    if not parsed or group not in {"monfri", "sat", "sun"}:
        return await admin_answer(
            message,
            state,
            "❌ Не понял формат. Пример: *10:00-20:00* или слово *выходной*.",
            reply_markup=_schedule_menu_kb(),
        )

    # какие дни обновляем
    if group == "monfri":
        dows = [0, 1, 2, 3, 4]
        title = "ПН–ПТ"
    elif group == "sat":
        dows = [5]
        title = "СБ"
    else:
        dows = [6]
        title = "ВС"

    # если выходной — оставляем время как есть, но is_working=0
    if parsed["is_working"] == 0:
        for dow in dows:
            exists = await db.fetchone("SELECT id,start_time,end_time FROM schedule WHERE day_of_week=? LIMIT 1", (dow,))
            if exists:
                await db.execute("UPDATE schedule SET is_working=0 WHERE day_of_week=?", (dow,))
            else:
                # если строки нет — создаём с дефолтным временем
                await db.execute(
                    "INSERT INTO schedule(day_of_week,start_time,end_time,is_working) VALUES(?,?,?,0)",
                    (dow, "10:00", "20:00"),
                )
    else:
        for dow in dows:
            exists = await db.fetchone("SELECT id FROM schedule WHERE day_of_week=? LIMIT 1", (dow,))
            if exists:
                await db.execute(
                    "UPDATE schedule SET start_time=?, end_time=?, is_working=1 WHERE day_of_week=?",
                    (parsed["start"], parsed["end"], dow),
                )
            else:
                await db.execute(
                    "INSERT INTO schedule(day_of_week,start_time,end_time,is_working) VALUES(?,?,?,1)",
                    (dow, parsed["start"], parsed["end"]),
                )

    await admin_soft_clear(state)
    text = await _render_schedule_text(db)
    await admin_answer(message, state, f"✅ Обновлено: *{title}*\n\n{text}", reply_markup=_schedule_menu_kb())


@router.callback_query(F.data == "admin:schedule:close")
async def admin_schedule_close(cb: CallbackQuery, state: FSMContext):
    await cb.answer()
    try:
        await admin_soft_clear(state)
    except Exception:
        pass
    await admin_answer(cb.message, state, "✅ Раздел 'График работы' закрыт.", reply_markup=admin_reply_menu())



@router.message(F.text == "🏖 Выходные/Отпуск")
async def admin_timeoff_entry(message: Message, config: Config, state: FSMContext, db: Database):
    """Раздел 'Выходные/Отпуск' — полностью через inline-календарь.

    1 клик по дню: переключение рабочий/выходной (schedule_overrides.is_working)
    🏖 пометка на закрытых днях
    """
    if not is_admin(message.from_user.id, config):
        return

    await _admin_soft_clear(state)
    today = dt.date.today()
    await _render_timeoff_calendar(
        message=message,
        db=db,
        year=today.year,
        month=today.month,
        state=state,
        edit=False,
    )




@router.callback_query(F.data == "adm:to:today")
async def adm_timeoff_today(cb: CallbackQuery, config: Config, state: FSMContext, db: Database):
    if not is_admin(cb.from_user.id, config):
        return await cb.answer("Нет доступа", show_alert=True)
    today = dt.date.today()
    await _render_timeoff_calendar(message=cb, db=db, year=today.year, month=today.month, state=state, edit=True)
    await cb.answer()


@router.callback_query(F.data.startswith("adm:to:nav:"))
async def adm_timeoff_nav(cb: CallbackQuery, config: Config, state: FSMContext, db: Database):
    if not is_admin(cb.from_user.id, config):
        return await cb.answer("Нет доступа", show_alert=True)
    # adm:to:nav:YYYY-MM:prev|next
    try:
        _, _, _, ym, direction = cb.data.split(":", 4)
        y, m = map(int, ym.split("-"))
        cur = dt.date(y, m, 1)
    except Exception:
        await cb.answer("Ошибка навигации", show_alert=True)
        return

    if direction == "prev":
        prev = (cur.replace(day=1) - dt.timedelta(days=1)).replace(day=1)
        y2, m2 = prev.year, prev.month
    else:
        # next month
        if cur.month == 12:
            y2, m2 = cur.year + 1, 1
        else:
            y2, m2 = cur.year, cur.month + 1

    await _render_timeoff_calendar(message=cb, db=db, year=y2, month=m2, state=state, edit=True)
    await cb.answer()


@router.callback_query(F.data.startswith("adm:to:toggle:"))
async def adm_timeoff_toggle(cb: CallbackQuery, config: Config, state: FSMContext, db: Database):
    if not is_admin(cb.from_user.id, config):
        return await cb.answer("Нет доступа", show_alert=True)

    # adm:to:toggle:YYYY-MM-DD
    try:
        iso = cb.data.split("adm:to:toggle:", 1)[1]
        day = dt.date.fromisoformat(iso)
    except Exception:
        await cb.answer("Некорректная дата", show_alert=True)
        return

    await _ensure_schedule_overrides_tables(db)
    row = await db.fetchone(
        "SELECT start_time,end_time,is_working FROM schedule_overrides WHERE date=?",
        (day.isoformat(),)
    )

    if not row:
        # нет override — 1-й клик: делаем выходной
        await db.execute(
            "INSERT INTO schedule_overrides(date,start_time,end_time,is_working) VALUES(?,?,?,?)",
            (day.isoformat(), None, None, 0),
        )
        await cb.answer("Закрыли 🏖")
    else:
        is_working = int(row["is_working"])
        st, et = row["start_time"], row["end_time"]

        if is_working == 0:
            # 2-й клик: делаем разовый рабочий день 💼
            # Если времена не заданы — берём из недельного расписания.
            if not (st and et):
                base = await db.fetchone(
                    "SELECT start_time,end_time FROM schedule WHERE day_of_week=?",
                    (day.weekday(),),
                )
                st = base["start_time"] if base else "10:00"
                et = base["end_time"] if base else "20:00"
            await db.execute(
                "UPDATE schedule_overrides SET start_time=?, end_time=?, is_working=1 WHERE date=?",
                (st, et, day.isoformat()),
            )
            await cb.answer("Открыли 💼")
        else:
            # 3-й клик: убрать override и вернуть день в «по умолчанию»
            await db.execute("DELETE FROM schedule_overrides WHERE date=?", (day.isoformat(),))
            await cb.answer("Вернули по умолчанию ✅")

    # перерендерим тот же месяц
    await _render_timeoff_calendar(message=cb, db=db, year=day.year, month=day.month, state=state, edit=True)


@router.callback_query(F.data == "adm:to:close")
async def adm_timeoff_close(cb: CallbackQuery, config: Config, state: FSMContext):
    if not is_admin(cb.from_user.id, config):
        return await cb.answer("Нет доступа", show_alert=True)

    # удаляем служебное сообщение календаря (если можем)
    try:
        data = await state.get_data()
    except Exception:
        data = {}

    mid = data.get("admin_timeoff_msg_id")
    if isinstance(mid, int):
        try:
            await cb.bot.delete_message(chat_id=cb.message.chat.id, message_id=mid)
        except Exception:
            pass

    try:
        await state.update_data(admin_timeoff_msg_id=None)
    except Exception:
        pass

    await admin_answer(cb.message, state, "✅ Раздел 'Выходные/Отпуск' закрыт.", reply_markup=admin_reply_menu())
    await cb.answer()

@router.callback_query(F.data == "adm:to:range_off")
async def adm_to_range_off(cb: CallbackQuery, config: Config, state: FSMContext):
    if not is_admin(cb.from_user.id, config):
        return await cb.answer("Нет доступа", show_alert=True)
    await cb.answer()
    await _admin_soft_clear(state)
    await state.update_data(mode="off")
    await state.set_state(AdminTimeOff.date_from)
    await admin_answer(cb.message, state, "Введите дату НАЧАЛА (YYYY-MM-DD), например 2026-02-10:")


@router.callback_query(F.data == "adm:to:range_hours")
async def adm_to_range_hours(cb: CallbackQuery, config: Config, state: FSMContext):
    if not is_admin(cb.from_user.id, config):
        return await cb.answer("Нет доступа", show_alert=True)
    await cb.answer()
    await _admin_soft_clear(state)
    await state.update_data(mode="hours")
    await state.set_state(AdminTimeOff.date_from)
    await admin_answer(cb.message, state, "Введите дату НАЧАЛА (YYYY-MM-DD), например 2026-02-10:")


@router.callback_query(F.data == "adm:to:block_window")
async def adm_to_block_window(cb: CallbackQuery, config: Config, state: FSMContext):
    if not is_admin(cb.from_user.id, config):
        return await cb.answer("Нет доступа", show_alert=True)
    await cb.answer()
    await _admin_soft_clear(state)
    await state.update_data(mode="block")
    await state.set_state(AdminTimeOff.one_date)
    await admin_answer(cb.message, state, "Введите дату (одну) YYYY-MM-DD, например 2026-02-10:")


@router.callback_query(F.data == "adm:to:show")
async def adm_to_show(cb: CallbackQuery, config: Config, state: FSMContext):
    if not is_admin(cb.from_user.id, config):
        return await cb.answer("Нет доступа", show_alert=True)
    await cb.answer()
    await _admin_soft_clear(state)
    await state.update_data(mode="show")
    await state.set_state(AdminTimeOff.one_date)
    await admin_answer(cb.message, state, "Введите дату YYYY-MM-DD, чтобы показать ограничения:")


@router.callback_query(F.data == "adm:to:clear")
async def adm_to_clear(cb: CallbackQuery, config: Config, state: FSMContext):
    if not is_admin(cb.from_user.id, config):
        return await cb.answer("Нет доступа", show_alert=True)
    await cb.answer()
    await _admin_soft_clear(state)
    await state.update_data(mode="clear")
    await state.set_state(AdminTimeOff.one_date)
    await admin_answer(cb.message, state, "Введите дату YYYY-MM-DD, чтобы очистить ограничения:")


@router.message(AdminTimeOff.date_from)
async def adm_to_date_from(message: Message, config: Config, state: FSMContext):
    if not is_admin(message.from_user.id, config):
        return
    try:
        d1 = dt.date.fromisoformat(message.text.strip())
    except Exception:
        return await admin_answer(message, state, "Неверный формат. Введите YYYY-MM-DD")
    await state.update_data(date_from=d1.isoformat())
    await state.set_state(AdminTimeOff.date_to)
    await admin_answer(message, state, "Введите дату КОНЦА (YYYY-MM-DD), например 2026-02-15:")


@router.message(AdminTimeOff.date_to)
async def adm_to_date_to(message: Message, config: Config, state: FSMContext, db: Database):
    if not is_admin(message.from_user.id, config):
        return
    data = await state.get_data()
    try:
        d1 = dt.date.fromisoformat(data["date_from"])
        d2 = dt.date.fromisoformat(message.text.strip())
    except Exception:
        return await admin_answer(message, state, "Неверный формат. Введите YYYY-MM-DD")
    if d2 < d1:
        return await admin_answer(message, state, "Дата конца меньше даты начала. Введите корректную дату конца.")

    await state.update_data(date_to=d2.isoformat())
    mode = data.get("mode")

    await db.execute("""
        CREATE TABLE IF NOT EXISTS schedule_overrides (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            date TEXT UNIQUE,
            start_time TEXT,
            end_time TEXT,
            is_working INTEGER NOT NULL DEFAULT 1
        )
    """)

    if mode == "off":
        day = d1
        while day <= d2:
            await db.execute(
                "INSERT INTO schedule_overrides(date,start_time,end_time,is_working) VALUES(?,?,?,?) "
                "ON CONFLICT(date) DO UPDATE SET start_time=excluded.start_time, end_time=excluded.end_time, is_working=excluded.is_working",
                (day.isoformat(), None, None, 0),
            )
            day += dt.timedelta(days=1)
        await _admin_soft_clear(state)
        return await admin_answer(message, state, f"✅ Выходные/отпуск установлен: {d1.isoformat()} — {d2.isoformat()}")

    if mode == "hours":
        await state.set_state(AdminTimeOff.start_time)
        return await admin_answer(message, state, "Введите время НАЧАЛА работы (HH:MM), например 12:00:")

    await _admin_soft_clear(state)
    await admin_answer(message, state, "Неизвестный режим. Откройте меню заново.")


@router.message(AdminTimeOff.start_time)
async def adm_to_hours_start(message: Message, config: Config, state: FSMContext):
    if not is_admin(message.from_user.id, config):
        return
    t = message.text.strip()
    if not re.fullmatch(r"\d{2}:\d{2}", t):
        return await admin_answer(message, state, "Неверный формат времени. Введите HH:MM (например 12:00)")
    await state.update_data(start_time=t)
    await state.set_state(AdminTimeOff.end_time)
    await admin_answer(message, state, "Введите время КОНЦА работы (HH:MM), например 18:00:")


@router.message(AdminTimeOff.end_time)
async def adm_to_hours_end(message: Message, config: Config, state: FSMContext, db: Database):
    if not is_admin(message.from_user.id, config):
        return
    t2 = message.text.strip()
    if not re.fullmatch(r"\d{2}:\d{2}", t2):
        return await admin_answer(message, state, "Неверный формат времени. Введите HH:MM (например 18:00)")
    data = await state.get_data()
    t1 = data.get("start_time")
    d1 = dt.date.fromisoformat(data["date_from"])
    d2 = dt.date.fromisoformat(data["date_to"])

    if t2 <= t1:
        return await admin_answer(message, state, "Время конца должно быть больше времени начала. Введите корректное время конца.")

    await db.execute("""
        CREATE TABLE IF NOT EXISTS schedule_overrides (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            date TEXT UNIQUE,
            start_time TEXT,
            end_time TEXT,
            is_working INTEGER NOT NULL DEFAULT 1
        )
    """)

    day = d1
    while day <= d2:
        await db.execute(
            "INSERT INTO schedule_overrides(date,start_time,end_time,is_working) VALUES(?,?,?,?) "
            "ON CONFLICT(date) DO UPDATE SET start_time=excluded.start_time, end_time=excluded.end_time, is_working=excluded.is_working",
            (day.isoformat(), t1, t2, 1),
        )
        day += dt.timedelta(days=1)

    await _admin_soft_clear(state)
    await admin_answer(message, state, f"✅ Часы работы установлены: {d1.isoformat()} — {d2.isoformat()} : {t1}–{t2}")


@router.message(AdminTimeOff.one_date)
async def adm_to_one_date(message: Message, config: Config, state: FSMContext, db: Database):
    if not is_admin(message.from_user.id, config):
        return
    data = await state.get_data()
    mode = data.get("mode")
    try:
        day = dt.date.fromisoformat(message.text.strip())
    except Exception:
        return await admin_answer(message, state, "Неверный формат. Введите YYYY-MM-DD")

    await db.execute("""
        CREATE TABLE IF NOT EXISTS schedule_blocks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            date TEXT NOT NULL,
            start_time TEXT NOT NULL,
            end_time TEXT NOT NULL,
            reason TEXT,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            UNIQUE(date, start_time, end_time)
        )
    """)

    if mode == "block":
        await state.update_data(one_date=day.isoformat())
        await state.set_state(AdminTimeOff.block_start)
        return await admin_answer(message, state, "Введите время НАЧАЛА блокировки (HH:MM), например 15:00:")

    if mode == "show":
        o = await db.fetchone("SELECT start_time,end_time,is_working FROM schedule_overrides WHERE date=?", (day.isoformat(),))
        blocks = await db.fetchall("SELECT start_time,end_time,reason FROM schedule_blocks WHERE date=? ORDER BY start_time", (day.isoformat(),))
        lines = [f"📅 {day.isoformat()}"]
        if o:
            if int(o["is_working"]) == 0:
                lines.append("— override: выходной день")
            else:
                lines.append(f"— override: часы {o['start_time']}–{o['end_time']}")
        else:
            lines.append("— override: нет")
        if blocks:
            lines.append("— блокировки:")
            for b in blocks:
                rr = f" ({b['reason']})" if b['reason'] else ""
                lines.append(f"   • {b['start_time']}–{b['end_time']}{rr}")
        else:
            lines.append("— блокировки: нет")
        await _admin_soft_clear(state)
        return await admin_answer(message, state, "\n".join(lines))

    if mode == "clear":
        await db.execute("DELETE FROM schedule_overrides WHERE date=?", (day.isoformat(),))
        await db.execute("DELETE FROM schedule_blocks WHERE date=?", (day.isoformat(),))
        await _admin_soft_clear(state)
        return await admin_answer(message, state, f"✅ Ограничения на {day.isoformat()} очищены.")

    await _admin_soft_clear(state)
    await admin_answer(message, state, "Неизвестный режим. Откройте меню заново.")


@router.message(AdminTimeOff.block_start)
async def adm_to_block_start(message: Message, config: Config, state: FSMContext):
    if not is_admin(message.from_user.id, config):
        return
    t = message.text.strip()
    if not re.fullmatch(r"\d{2}:\d{2}", t):
        return await admin_answer(message, state, "Неверный формат времени. Введите HH:MM")
    await state.update_data(block_start=t)
    await state.set_state(AdminTimeOff.block_end)
    await admin_answer(message, state, "Введите время КОНЦА блокировки (HH:MM), например 17:00:")


@router.message(AdminTimeOff.block_end)
async def adm_to_block_end(message: Message, config: Config, state: FSMContext, db: Database):
    if not is_admin(message.from_user.id, config):
        return
    t2 = message.text.strip()
    if not re.fullmatch(r"\d{2}:\d{2}", t2):
        return await admin_answer(message, state, "Неверный формат времени. Введите HH:MM")
    data = await state.get_data()
    t1 = data.get("block_start")
    day_iso = data.get("one_date")
    if not day_iso:
        await _admin_soft_clear(state)
        return await admin_answer(message, state, "Ошибка состояния. Откройте меню заново.")
    if t2 <= t1:
        return await admin_answer(message, state, "Время конца должно быть больше времени начала. Введите корректное время конца.")

    await db.execute("""
        CREATE TABLE IF NOT EXISTS schedule_blocks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            date TEXT NOT NULL,
            start_time TEXT NOT NULL,
            end_time TEXT NOT NULL,
            reason TEXT,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            UNIQUE(date, start_time, end_time)
        )
    """)

    await db.execute(
        "INSERT INTO schedule_blocks(date,start_time,end_time,reason) VALUES(?,?,?,?) "
        "ON CONFLICT(date,start_time,end_time) DO UPDATE SET reason=excluded.reason",
        (day_iso, t1, t2, "blocked"),
    )
    await _admin_soft_clear(state)
    await admin_answer(message, state, f"✅ Заблокировано {day_iso} : {t1}–{t2}")
