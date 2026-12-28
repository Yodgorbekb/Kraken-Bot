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
from app.services.userbot_delivery import UserbotDelivery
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
    userbot = UserbotDelivery(settings, database)
    download_queue = DownloadQueue(
        workers=settings.download_workers,
        download_dir=settings.download_dir,
        min_free_disk_mb=settings.min_free_disk_mb,
        storage_wait_seconds=settings.download_wait_seconds,
        pending=pending_jobs,
    )
    bot = Bot(
        token=settings.bot_token,
        session=AiohttpSession(timeout=300),
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    # BOT_USERNAME berilmagan bo'lsa (masalan serverda), username Telegram'dan olinadi.
    if not os.getenv("BOT_USERNAME", "").strip():
        me = await bot.get_me()
        settings = replace(settings, bot_username=f"@{me.username}")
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
            userbot,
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
        register_pinterest_router(settings, userbot, download_queue, database)
    )
    dispatcher.include_router(
        register_handlers(
            settings,
            userbot,
            download_queue,
            database,
            instagram_cookies=instagram_cookies,
            facebook_cookies=facebook_cookies,
            youtube_cookies=youtube_cookies,
        )
    )

    try:
        await userbot.start()
        await download_queue.start()
        await bot.delete_webhook(drop_pending_updates=True)
        logging.info(
            "TortibOl Bot started. workers=%s queue=unbounded metadata_workers=%s userbot_enabled=%s userbot_ready=%s",
            settings.download_workers,
            settings.metadata_workers,
            settings.userbot_enabled,
            userbot.ready,
        )
        await set_bot_commands(bot)
        restored = await pending_jobs.restore(bot, dispatcher)
        if restored:
            logging.info("Restored %s interrupted downloads.", restored)
        await dispatcher.start_polling(bot)
    finally:
        for close_coro in (
            download_queue.close(),
            userbot.close(),
            bot.session.close(),
        ):
            try:
                await close_coro
            except Exception:
                logging.exception("Cleanup error during shutdown")


if __name__ == "__main__":
    asyncio.run(main())
