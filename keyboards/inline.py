from __future__ import annotations

import datetime as dt

from aiogram.types import InlineKeyboardMarkup, KeyboardButton, ReplyKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder, ReplyKeyboardBuilder

NOOP = "noop"


# Russian month names (to avoid OS locale issues)
RU_MONTHS = ["Январь","Февраль","Март","Апрель","Май","Июнь","Июль","Август","Сентябрь","Октябрь","Ноябрь","Декабрь"]

def ru_month_title(year: int, month: int, *, with_year: bool = True) -> str:
    name = RU_MONTHS[month-1]
    return f"{name} {year}" if with_year else name

# ======================
# BOOKING (client) KBs
# ======================

def booking_services_kb(services: list[dict]) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()

    for s in services:
        kb.button(
            text=f"{s.get('name','Услуга')} • {int(s.get('price',0))}₽ • {int(s.get('duration_min',0))}м",
            callback_data=f"book:service:{int(s['id'])}"
        )
    kb.button(text="❌ Отмена", callback_data="book:cancel")
    kb.adjust(1)
    return kb.as_markup()


def booking_dates_kb(date_labels: list[tuple[str, str]]) -> InlineKeyboardMarkup:
    """date_labels: [(iso_date, label)]"""
    kb = InlineKeyboardBuilder()

    for iso_date, label in date_labels:
        kb.button(text=label, callback_data=f"book:date:{iso_date}")
    kb.button(text="🗓 Другая дата", callback_data="book:date_custom")
    kb.button(text="❌ Отмена", callback_data="book:cancel")
    kb.adjust(4)

    return kb.as_markup()



def booking_calendar_kb(*, year: int, month: int, enabled_dates: set[str], off_dates: set[str], full_dates: set[str], can_prev: bool = True, can_next: bool = True) -> InlineKeyboardMarkup:
    """
    Month calendar for booking.
    enabled_dates/off_dates/full_dates: sets of ISO dates (YYYY-MM-DD) that belong to this month.
    Enabled dates are clickable -> book:date:YYYY-MM-DD
    Off/full dates are visible but not clickable -> book:noop
    """
    kb = InlineKeyboardBuilder()

    # Title row
    month_name = ru_month_title(year, month, with_year=True)
    kb.button(text=f"🗓 {month_name}", callback_data="book:noop")
    kb.adjust(1)

    # Weekday header (Mon..Sun)
    for wd in ["Пн","Вт","Ср","Чт","Пт","Сб","Вс"]:
        kb.button(text=wd, callback_data="book:noop")
    kb.adjust(7)

    cal = dt.date(year, month, 1)
    first_wd = cal.weekday()  # 0=Mon
    days_in_month = (dt.date(year + (month//12), (month%12)+1, 1) - dt.timedelta(days=1)).day if month != 12 else (dt.date(year+1,1,1)-dt.timedelta(days=1)).day

    # Empty before first day
    for _ in range(first_wd):
        kb.button(text=" ", callback_data="book:noop")

    for day in range(1, days_in_month+1):
        iso = dt.date(year, month, day).isoformat()
        is_today = (iso == dt.date.today().isoformat())

        if iso in enabled_dates:
            # highlight today
            label = f"⭐{day}" if is_today else str(day)
            kb.button(text=label, callback_data=f"book:date:{iso}")
        elif iso in off_dates:
            # non-working / closed day
            kb.button(text=f"{day}🏖", callback_data="book:noop")
        elif iso in full_dates:
            # working but no free slots
            kb.button(text=f"{day}⛔", callback_data="book:noop")
        else:
            kb.button(text=" ", callback_data="book:noop")

    # Pad to complete last week
    total_cells = first_wd + days_in_month
    pad = (7 - (total_cells % 7)) % 7
    for _ in range(pad):
        kb.button(text=" ", callback_data="book:noop")

    # Layout the day grid (weeks)
    weeks = (first_wd + days_in_month + pad) // 7
    kb.adjust(1, 7, *([7]*weeks))

    # Navigation + actions
    nav = InlineKeyboardBuilder()
    if can_prev:
        nav.button(text="◀️", callback_data=f"book:cal:{year:04d}-{month:02d}:prev")
    else:
        nav.button(text=" ", callback_data="book:noop")
    nav.button(text="Сегодня", callback_data=f"book:cal:{dt.date.today():%Y-%m}:today")
    if can_next:
        nav.button(text="▶️", callback_data=f"book:cal:{year:04d}-{month:02d}:next")
    else:
        nav.button(text=" ", callback_data="book:noop")

    for b in nav.buttons:
        kb.add(b)

    kb.button(text="🗓 Другая дата", callback_data="book:date_custom")
    kb.button(text="❌ Отмена", callback_data="book:cancel")

    # Adjust nav row + last rows
    kb.adjust(1, 7, *([7]*weeks), 3, 1, 1)
    return kb.as_markup()


def booking_times_kb(times: list[str]) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()

    for t in times:
        kb.button(text=t, callback_data=f"book:time:{t}")
    kb.button(text="⬅️ Назад", callback_data="book:cancel")
    kb.adjust(4)

    return kb.as_markup()


def confirm_kb() -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()

    kb.button(text="✅ Подтвердить", callback_data="book:confirm")
    kb.button(text="❌ Отмена", callback_data="book:cancel")
    kb.adjust(4)
    return kb.as_markup()


def share_phone_kb() -> ReplyKeyboardMarkup:
    rb = ReplyKeyboardBuilder()
    rb.add(KeyboardButton(text="📲 Отправить номер телефона", request_contact=True))
    rb.add(KeyboardButton(text="⬅️ Назад", request_contact=False))
    rb.adjust(1)
    return rb.as_markup(resize_keyboard=True, one_time_keyboard=True)


# ======================
# ADMIN - simplified "Records"
# ======================

def admin_records_scope_kb() -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()

    kb.button(text="📅 Сегодня", callback_data="admin:rec:today")
    kb.button(text="🗓 Неделя", callback_data="admin:rec:week")
    kb.button(text="📆 Месяц", callback_data="admin:rec:month")
    kb.button(text="📅 Сегодня", callback_data="admin:calquick:today")
    kb.button(text="📆 Завтра", callback_data="admin:calquick:tomorrow")
    kb.adjust(2, 1, 1, 1)
    return kb.as_markup()


def admin_records_header_kb(scope: str) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()

    kb.button(text="🔄 Обновить", callback_data=f"admin:rec:refresh:{scope}")
    kb.button(text="⬅️ К периодам", callback_data="admin:records")
    kb.adjust(1, 1)
    return kb.as_markup()


def admin_records_day_header_kb(day_iso: str, page: int = 0, pages: int = 1) -> InlineKeyboardMarkup:
    """Header for day view. day_iso = YYYY-MM-DD"""
    kb = InlineKeyboardBuilder()

    kb.button(text="🔄 Обновить", callback_data=f"admin:calday:{day_iso}")
    kb.button(text="⬅️ К календарю", callback_data="admin:records")
    kb.adjust(1, 1)
    return kb.as_markup()


def admin_records_day_pager_kb(day_iso: str, page: int, pages: int) -> InlineKeyboardMarkup:
    """Pager for day cards (25 per page)."""
    kb = InlineKeyboardBuilder()

    prev_page = max(0, page - 1)
    next_page = min(pages - 1, page + 1)

    kb.button(text="◀️", callback_data=f"admin:calpage:{day_iso}:{prev_page}")
    kb.button(text=f"{page+1}/{pages}", callback_data=NOOP)
    kb.button(text="▶️", callback_data=f"admin:calpage:{day_iso}:{next_page}")
    kb.button(text="⬅️ К календарю", callback_data="admin:records")
    kb.adjust(3, 1)
    return kb.as_markup()



def admin_day_cards_control_kb(day_iso: str, page: int, pages: int, has_cards: bool = True) -> InlineKeyboardMarkup:
    """Control keyboard for opened day cards: pager + hide."""
    kb = InlineKeyboardBuilder()


    if pages > 1:
        prev_page = max(0, page - 1)
        next_page = min(pages - 1, page + 1)
        kb.button(text="◀️", callback_data=f"admin:calcards:{day_iso}:{prev_page}")
        kb.button(text=f"{page+1}/{pages}", callback_data=NOOP)
        kb.button(text="▶️", callback_data=f"admin:calcards:{day_iso}:{next_page}")

    if has_cards:
        kb.button(text="🧹 Скрыть карточки", callback_data=f"admin:calhide:{day_iso}")

    kb.adjust(3, 1)
    return kb.as_markup()

def admin_calendar_kb(
    year: int,
    month: int,
    marked_days: set[int],
    month_count: int | None = None,
    selected_day_iso: str | None = None,
    page: int = 0,
    pages: int = 1,
    show_open_cards: bool = False,
) -> InlineKeyboardMarkup:
    """Inline calendar for admin records.

    - marked_days: set of day numbers that have appointments
    - selected_day_iso: YYYY-MM-DD, optional. If provided, highlight selected day.
    - page/pages: optional pager for long day lists (shown as a row under the grid).
    """
    kb = InlineKeyboardBuilder()

    if month_count is not None:
        kb.button(text=f"Всего клиентов за месяц: {month_count}", callback_data=NOOP)


    # Navigation row
    ym = f"{year:04d}-{month:02d}"
    kb.button(text="«", callback_data=f"admin:calnav:{ym}:prev")
    title = ru_month_title(year, month, with_year=False)
    kb.button(text=title, callback_data=NOOP)
    kb.button(text="»", callback_data=f"admin:calnav:{ym}:next")

    # Weekday header
    for wd in ["Пн","Вт","Ср","Чт","Пт","Сб","Вс"]:
        kb.button(text=wd, callback_data=NOOP)

    first = dt.date(year, month, 1)
    first_wd = first.weekday()  # Mon=0
    # days in month
    if month == 12:
        next_month = dt.date(year+1, 1, 1)
    else:
        next_month = dt.date(year, month+1, 1)
    days_in_month = (next_month - dt.timedelta(days=1)).day

    # leading blanks
    for _ in range(first_wd):
        kb.button(text=" ", callback_data=NOOP)

    today = dt.date.today()
    sel_y = sel_m = sel_d = None
    if selected_day_iso:
        try:
            sel_y, sel_m, sel_d = map(int, selected_day_iso.split("-"))
        except Exception:
            sel_y = sel_m = sel_d = None
    for day in range(1, days_in_month+1):
        label = str(day)
        if day in marked_days:
            label = f"{label}•"
        # highlight selected day first; otherwise highlight today
        if sel_y == year and sel_m == month and sel_d == day:
            label = f"【{label}】"
        elif today.year == year and today.month == month and today.day == day:
            label = f"({label})"
        kb.button(text=label, callback_data=f"admin:calday:{year:04d}-{month:02d}-{day:02d}")

    # We intentionally DO NOT add trailing blank cells.
    # Telegram users воспринимают пустые кнопки как баг/мусор.

    # Optional pager for the list shown under the calendar
    if selected_day_iso and pages and pages > 1:
        prev_page = max(0, page - 1)
        next_page = min(pages - 1, page + 1)
        kb.button(text="◀️", callback_data=f"admin:calpage:{selected_day_iso}:{prev_page}")
        kb.button(text=f"{page+1}/{pages}", callback_data=NOOP)
        kb.button(text="▶️", callback_data=f"admin:calpage:{selected_day_iso}:{next_page}")

    # Optional: open full "cards" for the selected day (with action buttons)
    if show_open_cards and selected_day_iso:
        kb.button(text="🗂 Открыть карточки дня", callback_data=f"admin:calcards:{selected_day_iso}:0")

    kb.button(text="📅 Сегодня", callback_data="admin:calquick:today")
    kb.button(text="📆 Завтра", callback_data="admin:calquick:tomorrow")

    # Adjust: 1 info row, 3 nav, 7 header, then calendar grid rows (no trailing blanks)
    rows = [1, 3, 7]

    grid_cells = first_wd + days_in_month
    full_rows = grid_cells // 7
    last_row = grid_cells % 7
    rows += [7] * full_rows
    if last_row:
        rows += [last_row]

    # pager row (3) is optional
    if pages and pages > 1 and selected_day_iso:
        rows += [3]

    # open cards button (1) optional
    if show_open_cards and selected_day_iso:
        rows += [1]

    # today/tomorrow row (2)
    rows += [2]

    kb.adjust(*rows)
    return kb.as_markup()




# ======================
# ADMIN - TimeOff calendar (weekends/vacation)
# ======================

def admin_timeoff_calendar_kb(
    year: int,
    month: int,
    closed_days: set[int],
    open_days: set[int],
) -> InlineKeyboardMarkup:
    """Inline calendar for toggling closed/open days.

    - closed_days: дни месяца, которые явно закрыты (override is_working=0)
    - open_days: дни месяца, которые явно открыты (override is_working=1)
    - Marks: 🏖 closed, 💼 open override
    """
    kb = InlineKeyboardBuilder()

    ym = f"{year:04d}-{month:02d}"
    kb.button(text="«", callback_data=f"adm:to:nav:{ym}:prev")
    month_title = ru_month_title(year, month, with_year=True)
    kb.button(text=month_title, callback_data=NOOP)
    kb.button(text="»", callback_data=f"adm:to:nav:{ym}:next")

    for wd in ["Пн","Вт","Ср","Чт","Пт","Сб","Вс"]:
        kb.button(text=wd, callback_data=NOOP)

    first = dt.date(year, month, 1)
    first_wd = first.weekday()  # Mon=0
    if month == 12:
        next_month = dt.date(year+1, 1, 1)
    else:
        next_month = dt.date(year, month+1, 1)
    days_in_month = (next_month - dt.timedelta(days=1)).day

    for _ in range(first_wd):
        kb.button(text=" ", callback_data=NOOP)

    today = dt.date.today()
    for day in range(1, days_in_month+1):
        is_closed = day in closed_days
        label = f"{day}"
        if is_closed:
            label = f"{label}🏖"
        elif day in open_days:
            label = f"{label}💼"
        if today.year == year and today.month == month and today.day == day:
            label = f"({label})"
        kb.button(text=label, callback_data=f"adm:to:toggle:{year:04d}-{month:02d}-{day:02d}")

    kb.button(text="📅 Текущий месяц", callback_data="adm:to:today")
    kb.button(text="❌ Закрыть", callback_data="adm:to:close")

    rows = [3, 7]
    grid_cells = first_wd + days_in_month
    full_rows = grid_cells // 7
    last_row = grid_cells % 7
    rows += [7] * full_rows
    if last_row:
        rows += [last_row]
    rows += [2]

    kb.adjust(*rows)
    return kb.as_markup()

def admin_appt_actions_kb(appt_id: int, status: str) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()

    if status == "pending":
        kb.button(text="✅ Подтвердить", callback_data=f"adm:confirm:{appt_id}")
        kb.button(text="❌ Отменить", callback_data=f"adm:cancel:{appt_id}")
    elif status == "confirmed":
        kb.button(text="🏁 Выполнено", callback_data=f"adm:done:{appt_id}")
        kb.button(text="🚫 Неявка", callback_data=f"adm:noshow:{appt_id}")
        kb.button(text="❌ Отменить", callback_data=f"adm:cancel:{appt_id}")
    else:
        kb.button(text="❌ Отменить", callback_data=f"adm:cancel:{appt_id}")
    kb.adjust(2, 1)
    return kb.as_markup()


def admin_cancel_reason_kb(appt_id: int) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()

    kb.button(text="👤 Клиент попросил", callback_data=f"adm:cancelr:{appt_id}:client")
    kb.button(text="🤒 Мастер заболел", callback_data=f"adm:cancelr:{appt_id}:sick")
    kb.button(text="⚡ Форс-мажор", callback_data=f"adm:cancelr:{appt_id}:force")
    kb.button(text="✍️ Другое", callback_data=f"adm:cancelr:{appt_id}:other")
    kb.button(text="⬅️ Назад", callback_data=f"adm:cancelb:{appt_id}")
    kb.adjust(4)
    return kb.as_markup()


def admin_add_services_kb(services: list[dict]) -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()

    for s in services:
        kb.button(
            text=f"{s.get('name','Услуга')} • {int(s.get('price',0))}₽ • {int(s.get('duration_min',0))}м",
            callback_data=f"admadd:svc:{int(s['id'])}"
        )
    kb.button(text="❌ Отмена", callback_data="admin:add:cancel")
    kb.adjust(4)
    return kb.as_markup()


def admin_add_confirm_kb() -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()

    kb.button(text="✅ Создать запись", callback_data="admin:add:confirm")
    kb.button(text="❌ Отмена", callback_data="admin:add:cancel")
    kb.adjust(4)
    return kb.as_markup()


# ======================
# ADMIN BROADCAST KBs
# ======================

def broadcast_type_kb() -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()

    kb.button(text="✉️ Текст", callback_data="bc:type:text")
    kb.button(text="🖼 Фото + текст", callback_data="bc:type:photo")
    kb.button(text="🎥 Видео + текст", callback_data="bc:type:video")
    kb.button(text="🎬 Кружочек", callback_data="bc:type:video_note")
    kb.adjust(2, 2)
    return kb.as_markup()

def broadcast_confirm_kb() -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()

    kb.button(text="✅ Отправить", callback_data="bc:send")
    kb.button(text="❌ Отмена", callback_data="bc:cancel")
    kb.adjust(2)
    return kb.as_markup()

def broadcast_need_text_kb() -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()

    kb.button(text="➡️ Без текста", callback_data="bc:skip_text")
    kb.button(text="❌ Отмена", callback_data="bc:cancel")
    kb.adjust(1)
    return kb.as_markup()


def broadcast_cancel_kb() -> InlineKeyboardMarkup:
    kb = InlineKeyboardBuilder()

    kb.button(text="❌ Отмена", callback_data="bc:cancel")
    kb.adjust(1)
    return kb.as_markup()
