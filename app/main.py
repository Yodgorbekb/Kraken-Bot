from __future__ import annotations

import asyncio
import logging
import shutil
import os
from dataclasses import replace
from concurrent.futures import ThreadPoolExecutor
from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.client.telegram import TelegramAPIServer
from aiogram.enums import ParseMode
from aiogram.fsm.storage.memory import MemoryStorage

from app.config import Settings
from app.database import Database
from app.handlers.admin import build_admin_router
from app.handlers.downloads import register_handlers
from app.handlers.language import register_language_router, set_bot_commands
from app.i18n import CurrentUserMiddleware, LanguageStore, TranslateMiddleware
from app.handlers.facebook import register_facebook_router
from app.handlers.youtube_admin import register_youtube_admin_router
from app.services.youtube_cookies import YouTubeCookieManager
from app.handlers.pinterest import register_pinterest_router
from app.services.download_queue import DownloadQueue
from app.services.facebook_cookies import FacebookCookieManager
from app.services.instagram_cookies import (
    InstagramCookieManager,
    cleanup_stale_cookie_files,
)
from app.services.bot_api_delivery import BotAPIDelivery
from app.services.flood_retry import FloodRetryMiddleware
from app.services.pending_jobs import PendingJobs


async def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    )
    settings = Settings.from_env()
    if not settings.bot_token:
        raise RuntimeError("BOT_TOKEN .env faylida kiritilmagan.")

    settings.download_dir.mkdir(parents=True, exist_ok=True)
    settings.download_dir.chmod(0o700)
    settings.database_path.parent.mkdir(parents=True, exist_ok=True)

    database = Database(settings.database_path)
    await database.connect()

    # This release no longer uses a Telethon user session. Remove only the
    # legacy encrypted session/account metadata; all user and bot settings stay intact.
    legacy_userbot_session = await database.get_setting("telegram_userbot.session.v2", "")
    legacy_userbot_name = await database.get_setting("telegram_userbot.username", "")
    if legacy_userbot_session or legacy_userbot_name:
        await database.delete_setting("telegram_userbot.session.v2")
        await database.delete_setting("telegram_userbot.username")
        logging.info("Removed obsolete Telegram userbot session data from the database.")

    recovered = await database.recover_stale_downloads()
    if recovered:
        logging.warning("Recovered %s stale download records from the previous process.", recovered)

    # Jobs are process-local. Remove only this application's old temp folders
    # left behind after a previous crash/restart.
    cleaned = 0
    for temp_path in settings.download_dir.glob("tortibol-*"):
        if temp_path.is_dir():
            shutil.rmtree(temp_path, ignore_errors=True)
            cleaned += 1
    if cleaned:
        logging.info("Removed %s stale TortibOl temporary directories.", cleaned)
    cleaned_cookies = cleanup_stale_cookie_files(settings.download_dir)
    if cleaned_cookies:
        logging.info("Removed %s stale ephemeral Instagram cookie files.", cleaned_cookies)

    # Yuklashlar alohida oqimlarda ishlaydi: kichik serverda ham yetarli oqim bo'lsin.
    asyncio.get_running_loop().set_default_executor(
        ThreadPoolExecutor(max_workers=settings.download_workers + settings.metadata_workers + 4)
    )
    pending_jobs = PendingJobs(settings.database_path)
    instagram_cookies = InstagramCookieManager(settings, database)
    facebook_cookies = FacebookCookieManager(settings, database)
    youtube_cookies = YouTubeCookieManager(settings, database)
    download_queue = DownloadQueue(
        workers=settings.download_workers,
        download_dir=settings.download_dir,
        min_free_disk_mb=settings.min_free_disk_mb,
        storage_wait_seconds=settings.download_wait_seconds,
        pending=pending_jobs,
    )
    if settings.local_bot_api_url:
        api_server = TelegramAPIServer.from_base(
            settings.local_bot_api_url,
            is_local=True,
        )
        bot_session = AiohttpSession(api=api_server, timeout=1800)
        logging.info("Using Local Bot API server at %s", settings.local_bot_api_url)
    else:
        bot_session = AiohttpSession(timeout=300)
        logging.warning(
            "LOCAL_BOT_API_URL is not set. Files above the standard Bot API limit cannot be delivered."
        )

    bot = Bot(
        token=settings.bot_token,
        session=bot_session,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    # Verify the selected Bot API endpoint at startup. Compose may start the
    # bot container just before the Local Bot API HTTP listener becomes ready.
    attempts = 20 if settings.local_bot_api_url else 1
    me = None
    for attempt in range(attempts):
        try:
            me = await bot.get_me()
            break
        except Exception:
            if attempt + 1 >= attempts:
                await bot.session.close()
                raise
            logging.warning(
                "Bot API endpoint is not ready yet (%s/%s); retrying...",
                attempt + 1,
                attempts,
            )
            await asyncio.sleep(3)
    if me is None:
        raise RuntimeError("Telegram Bot API endpoint could not be initialized.")

    if not os.getenv("BOT_USERNAME", "").strip():
        settings = replace(settings, bot_username=f"@{me.username}")
    delivery = BotAPIDelivery(bot, settings)
    dispatcher = Dispatcher(storage=MemoryStorage())
    languages = LanguageStore(database)
    bot.session.middleware(TranslateMiddleware(languages, settings.bot_username))
    bot.session.middleware(FloodRetryMiddleware())
    dispatcher.update.outer_middleware(CurrentUserMiddleware())
    dispatcher.include_router(register_language_router(languages))
    dispatcher.include_router(
        build_admin_router(
            settings,
            database,
            delivery,
            download_queue,
            instagram_cookies=instagram_cookies,
        )
    )
    dispatcher.include_router(
        register_facebook_router(settings, database, facebook_cookies)
    )
    dispatcher.include_router(
        register_youtube_admin_router(settings, database, youtube_cookies)
    )
    dispatcher.include_router(
        register_pinterest_router(settings, delivery, download_queue, database)
    )
    dispatcher.include_router(
        register_handlers(
            settings,
            delivery,
            download_queue,
            database,
            instagram_cookies=instagram_cookies,
            facebook_cookies=facebook_cookies,
            youtube_cookies=youtube_cookies,
        )
    )

    try:
        await download_queue.start()
        await bot.delete_webhook(drop_pending_updates=True)
        logging.info(
            "TortibOl Bot started. workers=%s queue=unbounded metadata_workers=%s local_bot_api_configured=%s",
            settings.download_workers,
            settings.metadata_workers,
            delivery.ready,
        )
        await set_bot_commands(bot)
        restored = await pending_jobs.restore(bot, dispatcher)
        if restored:
            logging.info("Restored %s interrupted downloads.", restored)
        await dispatcher.start_polling(bot)
    finally:
        for close_coro in (
            download_queue.close(),
            bot.session.close(),
        ):
            try:
                await close_coro
            except Exception:
                logging.exception("Cleanup error during shutdown")


if __name__ == "__main__":
    asyncio.run(main())
