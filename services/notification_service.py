from __future__ import annotations

import datetime as dt
import json

from database import Database
from utils.helpers import dt_to_iso

async def queue_master_new_appointment(db: Database, text: str) -> None:
    await db.execute(
        "INSERT INTO notifications(target,kind,run_at,payload_json,status) VALUES('master','new_appt',?,?,'pending')",
        (dt_to_iso(dt.datetime.now()), json.dumps({"text": text}, ensure_ascii=False))
    )

async def queue_client_confirmed(db: Database, user_id: int, start_dt: dt.datetime, address: str) -> None:
    await db.execute(
        "INSERT INTO notifications(user_id,target,kind,run_at,payload_json) VALUES(?,?, 'confirmed', ?, ?)",
        (user_id, "client", dt_to_iso(dt.datetime.now()),
         json.dumps({"text": f"✅ Запись подтверждена! {start_dt:%d.%m} в {start_dt:%H:%M}\nАдрес: {address}"}, ensure_ascii=False))
    )

async def queue_client_reminders(
    db: Database,
    appt_id: int,
    user_id: int,
    start_dt: dt.datetime,
    address: str,
    service_name: str | None = None,
) -> None:
    """Поставить напоминания клиенту: за 24 часа и за 2 часа.

    Важно: если время напоминания уже в прошлом (например, запись через 1 час),
    такое уведомление не ставим, чтобы оно не улетело «сразу же».
    """

    now = dt.datetime.now()
    svc = f"💅 {service_name}\n" if service_name else ""

    run_24h = start_dt - dt.timedelta(hours=24)
    if run_24h > now:
        await db.execute(
            "INSERT INTO notifications(appointment_id,user_id,target,kind,run_at,payload_json) VALUES(?,?,?,?,?,?)",
            (
                appt_id,
                user_id,
                "client",
                "remind_24h",
                dt_to_iso(run_24h),
                json.dumps(
                    {
                        "text": (
                            "⏰ Напоминание о записи\n\n"
                            f"{svc}📅 {start_dt:%d.%m.%Y}\n"
                            f"⏰ {start_dt:%H:%M}\n"
                            f"📍 {address}"
                        )
                    },
                    ensure_ascii=False,
                ),
            ),
        )

    run_2h = start_dt - dt.timedelta(hours=2)
    if run_2h > now:
        await db.execute(
            "INSERT INTO notifications(appointment_id,user_id,target,kind,run_at,payload_json) VALUES(?,?,?,?,?,?)",
            (
                appt_id,
                user_id,
                "client",
                "remind_2h",
                dt_to_iso(run_2h),
                json.dumps(
                    {
                        "text": (
                            "⏰ Скоро встречаемся!\n\n"
                            f"{svc}📅 {start_dt:%d.%m.%Y}\n"
                            f"⏰ {start_dt:%H:%M}\n"
                            f"📍 {address}"
                        )
                    },
                    ensure_ascii=False,
                ),
            ),
        )

async def queue_after_visit(db: Database, appt_id: int, user_id: int, start_dt: dt.datetime) -> None:
    await db.execute(
        "INSERT INTO notifications(appointment_id,user_id,target,kind,run_at,payload_json) VALUES(?,?,?,?,?,?)",
        (appt_id, user_id, "client", "after_1h", dt_to_iso(start_dt + dt.timedelta(hours=1)),
         json.dumps({"text":"✨ Спасибо за визит! Как вам результат?"}, ensure_ascii=False))
    )
