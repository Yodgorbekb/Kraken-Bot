"""Authorize the dedicated Telethon account locally.

Run this interactively in the user's terminal:
    source .venv/bin/activate
    python setup_userbot.py

The phone login code and 2FA password are entered only in this terminal.
They are never printed by this script or sent to the bot.
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

from dotenv import load_dotenv
from telethon import TelegramClient


async def main() -> None:
    load_dotenv()

    api_id_raw = os.getenv("USERBOT_API_ID", "").strip()
    api_hash = os.getenv("USERBOT_API_HASH", "").strip()
    session_name = os.getenv(
        "USERBOT_SESSION",
        "sessions/tortibol_userbot",
    ).strip()

    if not api_id_raw or not api_hash:
        raise SystemExit(
            "USERBOT_API_ID va USERBOT_API_HASH .env faylida bo'lishi kerak."
        )

    try:
        api_id = int(api_id_raw)
    except ValueError as exc:
        raise SystemExit("USERBOT_API_ID butun son bo'lishi kerak.") from exc

    session_path = Path(session_name).expanduser()
    session_path.parent.mkdir(parents=True, exist_ok=True)
    session_path.parent.chmod(0o700)

    client = TelegramClient(
        str(session_path),
        api_id,
        api_hash,
        request_retries=5,
        connection_retries=5,
        auto_reconnect=True,
    )

    try:
        # Telethon prompts for phone number, login code and (when enabled)
        # 2FA password interactively in this local terminal.
        await client.start()
        me = await client.get_me()
        print("Userbot muvaffaqiyatli ulandi.")
        print(f"Telegram ID: {me.id}")
        print(f"Username: @{me.username}" if me.username else "Username: mavjud emas")
        print("Sessiya mahfiy. Uni hech kimga yubormang va GitHub'ga qo'ymang.")
    finally:
        await client.disconnect()

    session_file = session_path.with_suffix(".session")
    if session_file.exists():
        session_file.chmod(0o600)
        print(f"Sessiya fayli saqlandi: {session_file}")
        print("Fayl ruxsatlari: 600 (faqat egasi o'qiy oladi).")


if __name__ == "__main__":
    asyncio.run(main())
