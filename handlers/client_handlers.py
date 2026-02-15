from __future__ import annotations

import datetime as dt
import html
import re


def _extract_http_url(text: str) -> str:
    """Возвращает первую http(s) ссылку из текста (или пустую строку)."""
    if not text:
        return ""
    m = re.search(r"https?://\S+", str(text))
    if not m:
        return ""
    url = m.group(0).strip()
    # убрать закрывающую скобку/запятую/точку в конце (часто копируют так)
    url = url.rstrip(').,;!"\'')
    return url


def _strip_url(text: str, url: str) -> str:
    if not text:
        return ""
    if not url:
        return str(text).strip()
    return str(text).replace(url, "").strip()

from aiogram import Router, F
from aiogram.types import Message, InlineKeyboardMarkup, InlineKeyboardButton
from aiogram.fsm.context import FSMContext

from utils.telegram_safe import safe_answer
from config import Config
from keyboards.client import main_menu, info_menu, contacts_menu, profile_menu
from database import Database

router = Router()

async def _safe_delete(bot, chat_id: int, message_id: int | None) -> None:
    if not message_id:
        return
    try:
        await bot.delete_message(chat_id=chat_id, message_id=int(message_id))
    except Exception:
        pass


async def _cleanup_client_ui(message: Message, state: FSMContext | None) -> None:
    """Удаляет служебные сообщения UI (например, график работы), чтобы не висели в чате."""
    if state is None:
        return
    try:
        data = await state.get_data()
    except Exception:
        return
    # Удаляем параллельно, чтобы не тормозить интерфейс при переключениях.
    mids = [
        data.get("ui_workhours_msg_id"),
        data.get("ui_profile_msg_id"),
        data.get("ui_info_msg_id"),
        data.get("move_appts_msg_id"),
    ]
    # фильтруем корректные id
    mids = [int(x) for x in mids if isinstance(x, (int, str)) and str(x).isdigit() and int(x) > 0]
    if mids:
        import asyncio

        await asyncio.gather(
            *[message.bot.delete_message(chat_id=message.chat.id, message_id=mid) for mid in mids],
            return_exceptions=True,
        )

    try:
        await state.update_data(
            ui_workhours_msg_id=None,
            ui_profile_msg_id=None,
            ui_info_msg_id=None,
            move_appts_msg_id=None,
        )
    except Exception:
        pass


@router.message(F.text == "📋 ИНФОРМАЦИЯ И УСЛУГИ")
async def info(message: Message, state: FSMContext | None = None):
    await _cleanup_client_ui(message, state)
    await message.answer("📚 ВСЯ ИНФОРМАЦИЯ:", reply_markup=info_menu())

@router.message(F.text == "👤 ЛИЧНЫЙ КАБИНЕТ")
async def profile(message: Message, db: Database, state: FSMContext | None = None):
    await _cleanup_client_ui(message, state)
    row = await db.fetchone("SELECT id FROM users WHERE telegram_id=?", (message.from_user.id,))
    if not row:
        await safe_answer(message, "Чтобы открыть личный кабинет, сначала сделайте запись через «✏️ ЗАПИСАТЬСЯ ОНЛАЙН».", reply_markup=main_menu())
        return
    await safe_answer(message, "👤 ВАШ ПРОФИЛЬ:", reply_markup=profile_menu())

@router.message(F.text == "📍 КОНТАКТЫ И ВОПРОСЫ")
async def contacts(message: Message, state: FSMContext | None = None):
    await _cleanup_client_ui(message, state)
    await message.answer("📞 СВЯЗЬ И КОНТАКТЫ:", reply_markup=contacts_menu())

@router.message(F.text == "🛡️ ГАРАНТИЯ И БЕЗОПАСНОСТЬ")
async def safety(message: Message, state: FSMContext | None = None):
    await _cleanup_client_ui(message, state)
    text = (
        "🛡️ ВАША УВЕРЕННОСТЬ:\n\n"
        "• ГАРАНТИЯ 21 ДЕНЬ\n"
        "• ПРОЦЕСС СТЕРИЛИЗАЦИИ\n"
        "• ИСПОЛЬЗУЕМЫЕ МАТЕРИАЛЫ\n"
        "• ВАША БЕЗОПАСНОСТЬ\n"
    )
    await message.answer(text, reply_markup=main_menu())

@router.message(F.text == "⬅️ НАЗАД В ГЛАВНОЕ МЕНЮ")
async def back_main(message: Message, state: FSMContext | None = None):
    await _cleanup_client_ui(message, state)
    await message.answer("Главное меню 👇", reply_markup=main_menu())

@router.message(F.text == "💰 ПРАЙС-ЛИСТ")
async def price_list(message: Message, db: Database, state: FSMContext | None = None):
    await _cleanup_client_ui(message, state)
    rows = await db.fetchall("SELECT name, price, duration_min FROM services WHERE is_active=1 ORDER BY id")
    if not rows:
        return await message.answer("Прайс пока пуст.")
    txt = "💰 ПРАЙС-ЛИСТ\n\n"
    for r in rows:
        txt += f"• {r['name']} — {r['price']}₽ ({r['duration_min']} мин)\n"
    msg = await message.answer(txt)
    if state is not None:
        try:
            await state.update_data(ui_info_msg_id=msg.message_id)
        except Exception:
            pass

@router.message(F.text == "⏰ ГРАФИК РАБОТЫ")
async def work_hours(message: Message, db: Database, state: FSMContext | None = None):
    """
    Показывает график из БД:
    - базовое недельное расписание (schedule)
    - ближайшие исключения (schedule_overrides), чтобы клиент видел разовые рабочие/выходные дни
    """
    # --- helpers ---
    async def _ensure_schedule_tables() -> None:
        await db.execute("""
            CREATE TABLE IF NOT EXISTS schedule (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                day_of_week INTEGER UNIQUE,
                start_time TEXT NOT NULL,
                end_time TEXT NOT NULL,
                is_working INTEGER NOT NULL DEFAULT 1
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS schedule_overrides (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                date TEXT UNIQUE,
                start_time TEXT,
                end_time TEXT,
                is_working INTEGER NOT NULL DEFAULT 1
            )
        """)
        # seed rows per day_of_week only if missing (avoid duplicates)
        for dow in range(7):
            exists = await db.fetchone("SELECT 1 FROM schedule WHERE day_of_week=? LIMIT 1", (dow,))
            if not exists:
                await db.execute(
                    "INSERT INTO schedule(day_of_week,start_time,end_time,is_working) VALUES(?,?,?,?)",
                    (dow, "10:00", "20:00", 0 if dow == 6 else 1),
                )

    def _ru_day(dow: int) -> str:
        return ["Пн","Вт","Ср","Чт","Пт","Сб","Вс"][dow]

    def _fmt_hours(st: str | None, en: str | None) -> str:
        if st and en:
            return f"{st}–{en}"
        return "—"

    def _is_time(s: str | None) -> bool:
        return bool(s) and re.fullmatch(r"\d{2}:\d{2}", str(s)) is not None

    await _ensure_schedule_tables()

    # --- base weekly schedule ---
    rows = await db.fetchall("SELECT day_of_week,start_time,end_time,is_working FROM schedule ORDER BY day_of_week", ())
    base = {int(r["day_of_week"]): r for r in rows} if rows else {}

    lines: list[str] = []
    lines.append("🕒 *График работы мастера*\n")
    lines.append("*По умолчанию:*")
    for dow in range(7):
        r = base.get(dow)
        if not r:
            lines.append(f"• {_ru_day(dow)}: —")
            continue
        is_w = int(r["is_working"] or 0) == 1
        if not is_w:
            lines.append(f"• {_ru_day(dow)}: выходной 🏖")
        else:
            lines.append(f"• {_ru_day(dow)}: {_fmt_hours(r['start_time'], r['end_time'])}")

    # --- upcoming overrides (next 14 days) ---
    today = dt.date.today()
    horizon = today + dt.timedelta(days=14)
    ov_rows = await db.fetchall(
        "SELECT date,start_time,end_time,is_working FROM schedule_overrides WHERE date BETWEEN ? AND ? ORDER BY date",
        (today.isoformat(), horizon.isoformat()),
    )

    # Build list of meaningful exceptions (override differs from base day-of-week)
    exceptions: list[str] = []
    for r in ov_rows or []:
        try:
            day = dt.date.fromisoformat(str(r["date"]))
        except Exception:
            continue
        dow = day.weekday()
        base_r = base.get(dow)
        base_is_w = int(base_r["is_working"] or 0) == 1 if base_r else False
        base_st = base_r["start_time"] if base_r else None
        base_en = base_r["end_time"] if base_r else None

        ov_is_w = int(r["is_working"] or 0) == 1
        ov_st = r["start_time"]
        ov_en = r["end_time"]

        # If override has no times, we treat it as using base times when working
        eff_ov_st = ov_st if _is_time(ov_st) else base_st
        eff_ov_en = ov_en if _is_time(ov_en) else base_en

        changed = False
        if ov_is_w != base_is_w:
            changed = True
        elif ov_is_w and base_is_w:
            # both working — compare effective hours
            if (eff_ov_st or "") != (base_st or "") or (eff_ov_en or "") != (base_en or ""):
                changed = True

        if not changed:
            continue

        dlabel = f"{day:%d.%m} ({_ru_day(dow)})"
        if not ov_is_w:
            exceptions.append(f"• {dlabel}: выходной 🏖")
        else:
            h = _fmt_hours(eff_ov_st, eff_ov_en)
            # mark as special working day if base was day off
            if not base_is_w:
                exceptions.append(f"• {dlabel}: *работаем* 💼 {h}")
            else:
                exceptions.append(f"• {dlabel}: {h} (изменение)")

    if exceptions:
        lines.append("\n*Ближайшие изменения (до 14 дней):*")
        lines.extend(exceptions)

    msg = await message.answer("\n".join(lines), parse_mode="Markdown")
    if state is not None:
        try:
            await state.update_data(ui_workhours_msg_id=msg.message_id)
        except Exception:
            pass

@router.message(F.text == "🗺️ АДРЕС И КАРТА")
async def address(message: Message, config: Config, db: Database, state: FSMContext | None = None):
    await _cleanup_client_ui(message, state)

    # значения из БД (если админ менял), иначе fallback на .env
    raw_addr = await db.get_setting("master_address") or config.master_address or ""
    raw_map = await db.get_setting("master_map_url") or config.master_map_url or ""
    lat = await db.get_setting("master_lat")
    lon = await db.get_setting("master_lon")

    # если админ случайно вставил адрес + ссылку одной строкой — корректно разделяем
    map_url = _extract_http_url(raw_map) or _extract_http_url(raw_addr)
    addr = _strip_url(raw_addr, _extract_http_url(raw_addr))

    addr_h = html.escape(addr or "—")
    map_h = html.escape(map_url or "")

    # Красивый HTML-текст
    text = (
        f"📍 <b>Адрес салона</b>\n"
        f"{addr_h}"
    )

    kb = None

    if map_url and map_url.startswith(("http://", "https://")):
        text += (
            f"\n\n🧭 <b>Как добраться:</b>\n"
            f"{map_h}"
        )
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="🧭 Открыть карту", url=map_url)],
        ])

    await message.answer(text, parse_mode="HTML", reply_markup=kb)

    # Геометка (если задана) — отдельным сообщением (дорого-богато)
    if lat and lon:
        try:
            await message.answer_location(latitude=float(lat), longitude=float(lon))
        except Exception:
            pass

@router.message(F.text == "✉️ НАПИСАТЬ МАСТЕРУ")
async def write_master(message: Message, config: Config, state: FSMContext | None = None):
    await _cleanup_client_ui(message, state)
    contact = config.master_contact or "Контакт не указан"
    await message.answer(f"✉️ Написать мастеру: {contact}")
