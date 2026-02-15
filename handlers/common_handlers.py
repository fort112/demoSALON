from __future__ import annotations
from aiogram import Router, F
from aiogram.types import Message, CallbackQuery

from config import Config
from database import Database
from keyboards.client import main_menu
from services.booking_service import create_user_if_needed
from services.referral_service import try_attach_referrer
from utils.telegram_safe import safe_answer, safe_cb_answer

router = Router()

@router.callback_query(F.data == "noop")
async def noop_callback(cb: CallbackQuery):
    # Used for calendar/month headers etc.
    await safe_cb_answer(cb)


@router.message(F.text.in_({"/start","/menu"}))
async def start(message: Message, config: Config, db: Database):
    parts = (message.text or "").split(maxsplit=1)
    ref = parts[1].strip() if len(parts) == 2 else ""

    user_id = await create_user_if_needed(db, message.from_user.id)

    hello = f"✨ ДОБРО ПОЖАЛОВАТЬ К МАСТЕРУ {config.master_name.upper()}!\n\nВыберите раздел меню ниже 👇"
    await safe_answer(message, hello, reply_markup=main_menu())

    if ref:
        await try_attach_referrer(db, referred_user_id=user_id, ref_code=ref)
        await safe_answer(message, "🎁 Вы пришли по приглашению! Если вы посетите мастера — пригласившему начислится +150 баллов 😊")