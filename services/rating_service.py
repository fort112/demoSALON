from __future__ import annotations
from database import Database

def calc_status(points: int) -> str:
    if points <= 200:
        return "novice"
    if points <= 600:
        return "regular"
    if points <= 1200:
        return "vip"
    return "top"

STATUS_LABEL = {"novice":"НОВИЧОК","regular":"ПОСТОЯННЫЙ","vip":"VIP","top":"TOP"}

async def add_points(db: Database, user_id: int, points: int, reason: str) -> None:
    row = await db.fetchone("SELECT rating FROM users WHERE id=?", (user_id,))
    if not row:
        return
    new_points = int(row["rating"]) + int(points)
    status = calc_status(new_points)
    await db.execute("UPDATE users SET rating=?, status=? WHERE id=?", (new_points, status, user_id))
