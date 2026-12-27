from __future__ import annotations

import logging

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from aiogram.types import InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder

from app.database import Database

logger = logging.getLogger(__name__)


async def check_user_subscription(
    bot: Bot,
    database: Database,
    user_id: int,
) -> tuple[bool, list[dict], bool]:
    """Return (is_subscribed, missing_channels, configuration_error)."""

    enabled = await database.get_setting("mandatory_subscription", "0") == "1"
    if not enabled:
        return True, [], False

    channels = await database.list_channels()
    if not channels:
        logger.error("Mandatory subscription is enabled but no channels are configured.")
        return False, [], True

    missing: list[dict] = []
    configuration_error = False

    for channel in channels:
        chat_id = channel["chat_id"]
        lookup_id: int | str = int(chat_id) if str(chat_id).lstrip("-").isdigit() else chat_id
        try:
            member = await bot.get_chat_member(
                chat_id=lookup_id,
                user_id=user_id,
            )
            status = str(member.status)
            is_member = status in {"member", "administrator", "creator"}
            if status == "restricted":
                is_member = bool(getattr(member, "is_member", False))

            if not is_member:
                missing.append(channel)
        except TelegramAPIError:
            # Fail closed: a channel that the bot cannot inspect must not
            # silently pass the mandatory-subscription requirement.
            logger.exception(
                "Could not verify subscription for user=%s channel=%s",
                user_id,
                chat_id,
            )
            configuration_error = True
            missing.append(channel)

    return not missing and not configuration_error, missing, configuration_error


def build_subscription_keyboard(channels: list[dict]) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for channel in channels:
        invite_url = channel.get("invite_url")
        if invite_url:
            builder.button(
                text=f"➕ {str(channel['title'])[:48]}",
                url=invite_url,
            )

    builder.button(
        text="✅ Obunani tekshirish",
        callback_data="sub:check",
    )
    builder.adjust(1)
    return builder.as_markup()
