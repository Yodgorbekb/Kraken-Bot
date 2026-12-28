import unittest

from app.i18n import LanguageStore


class FakeDatabase:
    def __init__(self):
        self.values = {}

    async def get_setting(self, key, default=""):
        return self.values.get(key, default)

    async def set_setting(self, key, value):
        self.values[key] = value


class LanguageDefaultTests(unittest.IsolatedAsyncioTestCase):
    async def test_new_user_defaults_to_english_without_persisting_choice(self):
        database = FakeDatabase()
        store = LanguageStore(database)

        self.assertEqual(await store.get(42), "en")
        self.assertFalse(await store.is_selected(42))
        self.assertNotIn("lang:42", database.values)

    async def test_selected_language_is_persisted_and_used(self):
        database = FakeDatabase()
        store = LanguageStore(database)

        await store.set(42, "ru")

        self.assertEqual(await store.get(42), "ru")
        self.assertTrue(await store.is_selected(42))
        self.assertEqual(database.values["lang:42"], "ru")


if __name__ == "__main__":
    unittest.main()
