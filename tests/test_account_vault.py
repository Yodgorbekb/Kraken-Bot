import unittest

from app.services.account_vault import AccountVault, AccountVaultError


class AccountVaultTests(unittest.TestCase):
    def test_encrypted_session_can_be_restored_with_same_key(self):
        first = AccountVault("test-bot-token", "stable-test-key")
        second = AccountVault("test-bot-token", "stable-test-key")
        plaintext = "telegram-or-instagram-session-placeholder"

        encrypted = first.encrypt(plaintext)

        self.assertNotEqual(encrypted, plaintext)
        self.assertEqual(second.decrypt(encrypted), plaintext)

    def test_wrong_key_cannot_decrypt_saved_session(self):
        first = AccountVault("test-bot-token", "stable-test-key-a")
        second = AccountVault("test-bot-token", "stable-test-key-b")
        encrypted = first.encrypt("secret-session")

        with self.assertRaises(AccountVaultError):
            second.decrypt(encrypted)

    def test_session_vault_falls_back_to_bot_token(self):
        first = AccountVault("stable-bot-token")
        second = AccountVault("stable-bot-token")
        encrypted = first.encrypt("saved-session")
        self.assertEqual(second.decrypt(encrypted), "saved-session")


if __name__ == "__main__":
    unittest.main()
