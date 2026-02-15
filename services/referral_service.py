from __future__ import annotations
from database import Database

async def try_attach_referrer(db: Database, referred_user_id: int, ref_code: str) -> None:
    ref_code = (ref_code or "").strip()
    if not ref_code:
        return
    ref_row = await db.fetchone("SELECT id FROM users WHERE ref_code=?", (ref_code,))
    if not ref_row:
        return
    referrer_id = int(ref_row["id"])
    if referrer_id == referred_user_id:
        return
    try:
        await db.execute(
            "INSERT INTO referrals(referrer_id,referred_id,status,bonus_given) VALUES(?,?, 'pending', 0)",
            (referrer_id, referred_user_id)
        )
    except Exception:
        return

async def complete_referral_if_any(db: Database, referred_user_id: int) -> int | None:
    row = await db.fetchone(
        "SELECT id, referrer_id FROM referrals WHERE referred_id=? AND status='pending' ORDER BY id DESC LIMIT 1",
        (referred_user_id,)
    )
    if not row:
        return None
    await db.execute("UPDATE referrals SET status='completed' WHERE id=?", (row["id"],))
    return int(row["referrer_id"])
