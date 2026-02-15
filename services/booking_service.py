from __future__ import annotations

import datetime as dt
from database import Database
from utils.helpers import parse_hhmm, dt_to_iso, gen_ref_code

SLOT_STEP_MIN = 30


async def ensure_seed_data(db: Database) -> None:
    # Таблица overrides (конкретные даты): выходной / иное время работы / отпуск
    await db.execute(
        """
        CREATE TABLE IF NOT EXISTS schedule_overrides (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            date TEXT UNIQUE,          -- YYYY-MM-DD
            start_time TEXT,
            end_time TEXT,
            is_working INTEGER NOT NULL DEFAULT 1
        )
        """
    )

    # Таблица блокировок времени на конкретную дату (перерыв, занято и т.п.)
    await db.execute(
        """
        CREATE TABLE IF NOT EXISTS schedule_blocks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            date TEXT NOT NULL,
            start_time TEXT NOT NULL,
            end_time TEXT NOT NULL,
            reason TEXT,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            UNIQUE(date, start_time, end_time)
        )
        """
    )

    # расписание: чистим дубли по day_of_week (могли появиться в старых версиях)
    try:
        await db.execute("DELETE FROM schedule WHERE id NOT IN (SELECT MIN(id) FROM schedule GROUP BY day_of_week)")
    except Exception:
        pass
    # добавляем уникальность по дню недели (если возможно)
    try:
        await db.execute("CREATE UNIQUE INDEX IF NOT EXISTS ux_schedule_day_of_week ON schedule(day_of_week)")
    except Exception:
        pass

    # расписание по умолчанию
    row = await db.fetchone("SELECT id FROM schedule LIMIT 1")
    if not row:
        data = []
        for dow in range(7):
            # 6 = воскресенье (выходной)
            if dow == 6:
                data.append((dow, "10:00", "20:00", 0))
            else:
                data.append((dow, "10:00", "20:00", 1))
        await db.executemany(
            "INSERT INTO schedule(day_of_week,start_time,end_time,is_working) VALUES(?,?,?,?)",
            data,
        )

    # услуги по умолчанию (если пусто)
    srow = await db.fetchone("SELECT id FROM services LIMIT 1")
    if not srow:
        await db.executemany(
            "INSERT INTO services(name,category,price,duration_min,description,is_active) VALUES(?,?,?,?,?,1)",
            [
                ("Маникюр без покрытия", "Маникюр", 1500, 60, "Классический/аппаратный маникюр"),
                ("Маникюр + гель-лак", "Маникюр", 2500, 120, "Маникюр + покрытие гель-лак"),
                ("Снятие + маникюр + покрытие", "Маникюр", 3000, 150, "Снятие старого покрытия + полный комплекс"),
            ],
        )


async def list_active_services(db: Database) -> list[dict]:
    rows = await db.fetchall(
        "SELECT id,name,price,duration_min FROM services WHERE is_active=1 ORDER BY id ASC"
    )
    return [dict(r) for r in rows]


async def get_service(db: Database, service_id: int) -> dict | None:
    r = await db.fetchone("SELECT * FROM services WHERE id=? AND is_active=1", (service_id,))
    return dict(r) if r else None


async def get_working_window(db: Database, day: dt.date) -> tuple[dt.time, dt.time] | None:
    # 1) override на конкретную дату
    o = await db.fetchone(
        "SELECT start_time,end_time,is_working FROM schedule_overrides WHERE date=?",
        (day.isoformat(),)
    )
    if o:
        if int(o["is_working"]) == 0:
            return None
        return parse_hhmm(o["start_time"]), parse_hhmm(o["end_time"])

    # 2) базовый weekly schedule
    dow = day.weekday()
    row = await db.fetchone(
        "SELECT start_time,end_time,is_working FROM schedule WHERE day_of_week=?", (dow,)
    )
    if not row or int(row["is_working"]) == 0:
        return None
    return parse_hhmm(row["start_time"]), parse_hhmm(row["end_time"])



async def is_day_closed(db: Database, day: dt.date) -> bool:
    """True if the date is explicitly закрыта (schedule_overrides.is_working=0)."""
    try:
        o = await db.fetchone(
            "SELECT is_working FROM schedule_overrides WHERE date=?",
            (day.isoformat(),)
        )
        return bool(o) and int(o["is_working"]) == 0
    except Exception:
        return False

async def list_busy_intervals(db: Database, day: dt.date) -> list[tuple[dt.datetime, dt.datetime]]:
    start_iso = f"{day:%Y-%m-%d} 00:00"
    end_iso = f"{day:%Y-%m-%d} 23:59"
    rows = await db.fetchall(
        "SELECT start_dt,end_dt FROM appointments "
        "WHERE status IN ('pending','confirmed') AND start_dt BETWEEN ? AND ?",
        (start_iso, end_iso),
    )
    out: list[tuple[dt.datetime, dt.datetime]] = []
    for r in rows:
        s = dt.datetime.strptime(r["start_dt"], "%Y-%m-%d %H:%M")
        e = dt.datetime.strptime(r["end_dt"], "%Y-%m-%d %H:%M")
        out.append((s, e))

    # Добавляем ручные блокировки времени (перерыв, занято и т.п.)
    try:
        b_rows = await db.fetchall(
            "SELECT start_time,end_time FROM schedule_blocks WHERE date=?",
            (day.isoformat(),)
        )
        for br in b_rows:
            bs_t = dt.datetime.combine(day, parse_hhmm(br["start_time"]))
            be_t = dt.datetime.combine(day, parse_hhmm(br["end_time"]))
            out.append((bs_t, be_t))
    except Exception:
        pass

    return out


def _overlaps(a_start: dt.datetime, a_end: dt.datetime, b_start: dt.datetime, b_end: dt.datetime) -> bool:
    return a_start < b_end and b_start < a_end


async def list_free_times(db: Database, day: dt.date, duration_min: int) -> list[str]:
    # Жёсткая защита: если админ явно закрыл день (override is_working=0),
    # то слоты не должны появляться ни при каких условиях.
    # Это также страхует от любых расхождений логики в get_working_window.
    if await is_day_closed(db, day):
        return []

    window = await get_working_window(db, day)
    if not window:
        return []

    start_t, end_t = window
    day_start = dt.datetime.combine(day, start_t)
    day_end = dt.datetime.combine(day, end_t)

    busy = await list_busy_intervals(db, day)

    free: list[str] = []
    t = day_start
    delta = dt.timedelta(minutes=SLOT_STEP_MIN)
    dur = dt.timedelta(minutes=int(duration_min))

    now = dt.datetime.now()
    while t + dur <= day_end:
        # не показываем прошедшее время для сегодняшней даты
        if day == now.date() and t < now:
            t += delta
            continue
        if all(not _overlaps(t, t + dur, b_s, b_e) for b_s, b_e in busy):
            free.append(t.strftime("%H:%M"))
        t += delta

    return free


async def create_user_if_needed(db: Database, telegram_id: int) -> int:
    row = await db.fetchone("SELECT id, ref_code FROM users WHERE telegram_id=?", (telegram_id,))
    if row:
        if not row["ref_code"]:
            await db.execute("UPDATE users SET ref_code=? WHERE id=?", (gen_ref_code(), row["id"]))
        return int(row["id"])
    return await db.execute(
        "INSERT INTO users(telegram_id, ref_code) VALUES(?,?)",
        (telegram_id, gen_ref_code()),
    )


async def update_user_profile(db: Database, telegram_id: int, full_name: str, phone: str) -> int:
    user_id = await create_user_if_needed(db, telegram_id)
    await db.execute(
        "UPDATE users SET full_name=COALESCE(NULLIF(?,''), full_name), "
        "phone=COALESCE(NULLIF(?,''), phone) "
        "WHERE id=?",
        (full_name.strip(), phone.strip(), user_id),
    )
    return user_id


async def create_appointment(
    db: Database,
    telegram_id: int,
    service_id: int,
    start_dt: dt.datetime,
    duration_min: int,
) -> int:
    user_id = await create_user_if_needed(db, telegram_id)

    end_dt = start_dt + dt.timedelta(minutes=int(duration_min))
    created_at = dt.datetime.now()

    confirm_deadline = created_at + dt.timedelta(hours=1)
    cancel_deadline = start_dt - dt.timedelta(hours=24)

    appt_id = await db.execute(
        "INSERT INTO appointments(user_id,service_id,start_dt,end_dt,status,confirm_deadline,cancel_deadline) "
        "VALUES(?,?,?,?, 'pending', ?, ?)",
        (user_id, service_id, dt_to_iso(start_dt), dt_to_iso(end_dt),
         dt_to_iso(confirm_deadline), dt_to_iso(cancel_deadline)),
    )
    return appt_id