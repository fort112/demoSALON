from __future__ import annotations
import asyncio
import logging

from aiogram import Bot, Dispatcher
from aiogram.enums import ParseMode
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.aiohttp import AiohttpSession


from config import load_config, Config
from database import Database
from utils.logging_setup import setup_logging
from middlewares.fsm_lock import FSMLockMiddleware
from middlewares.menu_cleanup import MenuCleanupMiddleware

from handlers.common_handlers import router as common_router
from handlers.client_handlers import router as client_router
from handlers.booking_handlers import router as booking_router
from handlers.profile_handlers import router as profile_router
from handlers.portfolio_handlers import router as portfolio_router
from handlers.admin_handlers import router as admin_router
from handlers.admin_services_handlers import router as admin_services_router
from handlers.admin_service_manage import router as admin_service_manage_router
from handlers.admin_portfolio_handlers import router as admin_portfolio_router
from handlers.admin_broadcast_handlers import router as admin_broadcast_router


from utils.notifications import notifications_worker, pending_autocancel_worker

log = logging.getLogger("main")

async def main():
    config: Config = load_config()
    setup_logging(config.log_path)

    db = Database(config.db_path)
    await db.connect()
    await db.init_schema()

    # Network stability:
    # - keep request timeouts lower to avoid "hanging" updates for ~60s
    # - safe_* helpers will retry short failures
    # IMPORTANT (aiogram v3): AiohttpSession expects a *number of seconds* here,
    # not aiohttp.ClientTimeout. Otherwise dispatcher can't sum timeouts and will crash.
    session = AiohttpSession(timeout=20)
    bot = Bot(
        token=config.bot_token,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
        session=session,
    )

    dp = Dispatcher()

    dp.message.middleware(MenuCleanupMiddleware())
    dp.message.middleware(FSMLockMiddleware())
    dp.callback_query.middleware(FSMLockMiddleware())

    dp.include_router(common_router)
    dp.include_router(client_router)
    dp.include_router(profile_router)
    dp.include_router(portfolio_router)
    dp.include_router(booking_router)

    dp.include_router(admin_router)
    dp.include_router(admin_services_router)
    dp.include_router(admin_service_manage_router)
    dp.include_router(admin_portfolio_router)
    dp.include_router(admin_broadcast_router)

    master_chat_id = next(iter(config.admin_ids), None)
    notif_task = asyncio.create_task(notifications_worker(bot, db, master_chat_id))
    autocancel_task = asyncio.create_task(pending_autocancel_worker(db))

    try:
        log.info("🤖 Bot starting polling...")
        # timeout=30 keeps long-polling stable and reduces reconnect churn
        await dp.start_polling(bot, db=db, config=config, timeout=30)
    finally:
        notif_task.cancel()
        autocancel_task.cancel()
        await db.close()
        await bot.session.close()

if __name__ == "__main__":
    asyncio.run(main())
