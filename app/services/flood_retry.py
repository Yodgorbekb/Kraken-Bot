from __future__ import annotations

import asyncio
import logging

from aiogram.client.session.middlewares.base import BaseRequestMiddleware
from aiogram.exceptions import TelegramRetryAfter

logger = logging.getLogger(__name__)


class FloodRetryMiddleware(BaseRequestMiddleware):
    """Telegram "retry after" desa, kutib bir marta qayta yuboradi."""

    async def __call__(self, make_request, bot, method):
        try:
            return await make_request(bot, method)
        except TelegramRetryAfter as exc:
            if exc.retry_after > 30:
                raise
            logger.warning("Telegram flood limit: waiting %s s", exc.retry_after)
            await asyncio.sleep(exc.retry_after + 0.5)
            return await make_request(bot, method)
