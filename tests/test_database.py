import tempfile
import unittest
from pathlib import Path

from app.database import Database


class DatabaseDownloadIdTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.database = Database(Path(self.temp.name) / "tortibol.sqlite3")
        await self.database.connect()

    async def asyncTearDown(self):
        self.temp.cleanup()

    async def test_each_download_receives_its_own_insert_id(self):
        first = await self.database.start_download(1001, "instagram", "media")
        second = await self.database.start_download(1002, "instagram", "song-recognition")
        third = await self.database.start_download(1003, "youtube", "video")

        self.assertGreater(first, 0)
        self.assertEqual(len({first, second, third}), 3)

        await self.database.finish_download(first, "success")
        await self.database.finish_download(second, "failed", "sample error")
        await self.database.finish_download(third, "running")

        rows = await self.database._execute(
            "SELECT id, status FROM downloads ORDER BY id",
            fetch="all",
        )
        self.assertEqual(
            [(row["id"], row["status"]) for row in rows],
            [(first, "success"), (second, "failed"), (third, "running")],
        )

    async def test_recover_stale_downloads_only_changes_queued_and_running(self):
        queued_id = await self.database.start_download(1, "instagram", "media")
        running_id = await self.database.start_download(2, "youtube", "video")
        success_id = await self.database.start_download(3, "youtube", "audio")
        await self.database.finish_download(running_id, "running")
        await self.database.finish_download(success_id, "success")

        recovered = await self.database.recover_stale_downloads()
        self.assertEqual(recovered, 2)

        rows = await self.database._execute(
            "SELECT id, status, error FROM downloads ORDER BY id",
            fetch="all",
        )
        values = {row["id"]: (row["status"], row["error"]) for row in rows}
        self.assertEqual(values[queued_id][0], "failed")
        self.assertEqual(values[running_id][0], "failed")
        self.assertIn("qayta ishga tush", values[queued_id][1].lower())
        self.assertEqual(values[success_id][0], "success")

    async def test_delete_setting_removes_only_requested_key(self):
        await self.database.set_setting("telegram_userbot.session.v2", "encrypted-session")
        await self.database.set_setting("mandatory_subscription", "1")

        await self.database.delete_setting("telegram_userbot.session.v2")

        self.assertEqual(await self.database.get_setting("telegram_userbot.session.v2"), "")
        self.assertEqual(await self.database.get_setting("mandatory_subscription"), "1")

    async def test_recent_errors_and_platform_statistics(self):
        download_id = await self.database.start_download(5, "instagram", "media")
        await self.database.finish_download(download_id, "failed", "public link unavailable")
        await self.database.start_download(5, "youtube", "video")

        errors = await self.database.get_recent_download_errors()
        stats = await self.database.get_platform_statistics()

        self.assertEqual(errors[0]["id"], download_id)
        self.assertEqual(stats["instagram"]["failed"], 1)
        self.assertEqual(stats["youtube"]["active"], 1)


if __name__ == "__main__":
    unittest.main()
