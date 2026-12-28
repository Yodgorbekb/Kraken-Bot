from __future__ import annotations

import json
import os
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


def load_dotenv_file(path: Path = Path(".env")) -> None:
    """Load the simple KEY=value entries used by this project's .env file."""
    if not path.is_file():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        if key:
            os.environ.setdefault(key, value)


def main() -> None:
    load_dotenv_file()
    token = os.getenv("BOT_TOKEN", "").strip()
    if not token:
        raise SystemExit("BOT_TOKEN .env faylida yoki environment'da kiritilmagan.")

    print(
        "Bu bir martalik amal botni Telegram cloud Bot API serveridan chiqaradi.\n"
        "Avval eski bot jarayonini to'xtatganingizga ishonch hosil qiling.\n"
        "Keyin bot Local Bot API serveriga o'tishi kerak."
    )
    confirmation = input("Davom etish uchun LOGOUT deb yozing: ").strip()
    if confirmation != "LOGOUT":
        print("Bekor qilindi. Hech narsa o'zgartirilmadi.")
        return

    request = Request(
        f"https://api.telegram.org/bot{token}/logOut",
        data=b"",
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urlopen(request, timeout=60) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except (HTTPError, URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
        raise SystemExit(
            f"Cloud Bot API logOut so'rovi bajarilmadi: {type(exc).__name__}. "
            "Bot hali cloud serverda ro'yxatdan o'tgan bo'lishi mumkin."
        ) from exc

    if payload.get("ok") is True and payload.get("result") is True:
        print(
            "Muvaffaqiyatli: bot cloud Bot API'dan chiqarildi. Endi Local Bot API "
            "serverini ishga tushirib, botni yangi endpoint orqali boshlang."
        )
    else:
        description = str(payload.get("description", "Noma'lum javob"))[:300]
        raise SystemExit(f"Telegram logOut so'rovi muvaffaqiyatli bo'lmadi: {description}")


if __name__ == "__main__":
    main()
