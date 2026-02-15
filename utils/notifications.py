from __future__ import annotations
import asyncio
import logging
import datetime as dt
import json
from aiogram import Bot
from database import Database

import re

def _extract_first_url(text: str) -> str:
    m = re.search(r'(https?://[^\s<>"\']+)', (text or "").strip())
    return m.group(1) if m else ""

def _is_valid_url(url: str) -> bool:
    return isinstance(url, str) and (url.startswith("http://") or url.startswith("https://"))

async def _get_location_lines(db: Database):
    addr = await db.get_setting("master_address") if hasattr(db, "get_setting") else None
    map_raw = await db.get_setting("master_map_url") if hasattr(db, "get_setting") else None
    addr = (addr or "").strip()
    map_url = _extract_first_url(map_raw or "") or (map_raw or "")
    map_url = map_url.strip()
    if not _is_valid_url(map_url):
        map_url = ""
    lines = []
    if addr:
        lines.append(f"📍 {addr}")
    if map_url:
        lines.append(f"🧭 {map_url}")
    return lines

def _apply_location_to_message(msg: str, loc_lines: list[str]) -> str:
    if not loc_lines:
        return msg
    lines = msg.splitlines()
    # remove old address/map lines
    new_lines=[]
    for ln in lines:
        s = ln.strip()
        if re.match(r'^https?://\S+$', s):
            continue
        if s.startswith("📍"):
            continue
        if s.startswith("Адрес:"):
            continue
        if s.startswith("🧭"):
            continue
        if s.startswith("🗺"):
            continue
        new_lines.append(ln)
    # append location lines at end (after blank line if not present)
    if new_lines and new_lines[-1].strip() != "":
        new_lines.append("")
    new_lines.extend(loc_lines)
    return "\n".join(new_lines)


log = logging.getLogger("notifications")

async def notifications_worker(bot: Bot, db: Database, master_chat_id: int | None, poll_interval: float = 30.0):
    while True:
        try:
            now_iso = dt.datetime.now().strftime("%Y-%m-%d %H:%M")
            rows = await db.fetchall(
                "SELECT * FROM notifications WHERE status='pending' AND run_at <= ? ORDER BY run_at ASC LIMIT 30",
                (now_iso,)
            )
            for row in rows:
                notif_id = row["id"]
                try:
                    target = row["target"]
                    payload = row["payload_json"]
                    payload_obj = json.loads(payload) if payload else {}
                    msg = payload_obj.get("text") or "🔔 Уведомление"

                    # Подставляем актуальные адрес/карту (могли измениться в админке после создания уведомления)
                    try:
                        if target == "client" and row["kind"] in ("remind_24h", "remind_2h", "confirmed", "moved_confirmed", "moved_ok", "move_ok"):
                            loc_lines = await _get_location_lines(db)
                            msg = _apply_location_to_message(msg, loc_lines)
                        elif target == "client" and ("Скоро встречаемся" in msg or "Напоминание о записи" in msg or "Запись подтверждена" in msg or "Адрес:" in msg or "📍" in msg):
                            loc_lines = await _get_location_lines(db)
                            msg = _apply_location_to_message(msg, loc_lines)
                    except Exception:
                        pass

                    if target == "master" and master_chat_id:
                        await bot.send_message(master_chat_id, msg)
                    elif target == "client" and row["user_id"]:
                        u = await db.fetchone("SELECT telegram_id FROM users WHERE id=?", (row["user_id"],))
                        if u:
                            await bot.send_message(int(u["telegram_id"]), msg)

                    await db.execute("UPDATE notifications SET status='sent' WHERE id=?", (notif_id,))
                except Exception as e:
                    log.exception("Failed to send notification id=%s", notif_id)
                    await db.execute(
                        "UPDATE notifications SET tries=tries+1, last_error=?, status=CASE WHEN tries+1>=5 THEN 'failed' ELSE 'pending' END WHERE id=?",
                        (str(e), notif_id)
                    )
        except Exception:
            log.exception("notifications_worker loop error")
        await asyncio.sleep(poll_interval)

async def pending_autocancel_worker(db: Database, poll_interval: float = 300.0):
    while True:
        try:
            now_iso = dt.datetime.now().strftime("%Y-%m-%d %H:%M")
            rows = await db.fetchall(
                "SELECT id,user_id FROM appointments WHERE status='pending' AND confirm_deadline IS NOT NULL AND confirm_deadline < ? LIMIT 100",
                (now_iso,)
            )
            for row in rows:
                appt_id = row["id"]
                await db.execute(
                    "UPDATE appointments SET status='cancelled', cancelled_by='system', cancel_reason='auto_cancel_not_confirmed' WHERE id=?",
                    (appt_id,)
                )
                await db.execute(
                    "INSERT INTO notifications(appointment_id,user_id,target,kind,run_at,payload_json) VALUES(?,?,?,?,?,?)",
                    (appt_id, row["user_id"], "client", "auto_cancel",
                     now_iso, json.dumps({"text":"❌ Запись автоматически отменена, т.к. не была подтверждена мастером в течение 1 часа."}, ensure_ascii=False))
                )
        except Exception:
            log.exception("pending_autocancel_worker loop error")
        await asyncio.sleep(poll_interval)