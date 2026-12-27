from __future__ import annotations

import base64
import hashlib

from cryptography.fernet import Fernet, InvalidToken


class AccountVaultError(RuntimeError):
    pass


class AccountVault:
    """Encrypt account sessions before storing them in the persistent database."""

    def __init__(self, bot_token: str, explicit_key: str = "") -> None:
        seed = explicit_key.strip() or bot_token.strip()
        if not seed:
            raise AccountVaultError("Session vault key is not configured.")
        derived = hashlib.pbkdf2_hmac(
            "sha256",
            seed.encode("utf-8"),
            b"tortibol/account-vault/v2",
            390_000,
            dklen=32,
        )
        self._fernet = Fernet(base64.urlsafe_b64encode(derived))

    def encrypt(self, value: str) -> str:
        return self._fernet.encrypt(value.encode("utf-8")).decode("ascii")

    def decrypt(self, value: str) -> str:
        try:
            return self._fernet.decrypt(value.encode("ascii")).decode("utf-8")
        except (InvalidToken, UnicodeError, ValueError) as exc:
            raise AccountVaultError(
                "Saqlangan akkaunt sessiyasini ochib bo'lmadi. SESSION_VAULT_KEY o'zgargan bo'lishi mumkin."
            ) from exc
