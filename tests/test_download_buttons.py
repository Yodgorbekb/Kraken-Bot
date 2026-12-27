import unittest

from app.handlers.downloads import AUDIO_ACTION, VIDEO_ACTION, _make_youtube_keyboard


class DownloadButtonTests(unittest.TestCase):
    def test_youtube_quality_buttons_use_handler_action_names(self):
        markup = _make_youtube_keyboard("TOKEN123", (2160, 1080, 720, 480, 360))
        callbacks = [
            button.callback_data
            for row in markup.inline_keyboard
            for button in row
        ]
        self.assertEqual(
            callbacks,
            [
                f"yt:{VIDEO_ACTION}:TOKEN123:2160",
                f"yt:{VIDEO_ACTION}:TOKEN123:1080",
                f"yt:{VIDEO_ACTION}:TOKEN123:720",
                f"yt:{VIDEO_ACTION}:TOKEN123:480",
                f"yt:{VIDEO_ACTION}:TOKEN123:360",
                f"yt:{AUDIO_ACTION}:TOKEN123",
            ],
        )

    def test_all_supplied_youtube_qualities_are_shown(self):
        heights = (4320, 2880, 2160, 1440, 1080, 720, 480, 360, 240, 144)
        markup = _make_youtube_keyboard("TOKEN123", heights)
        callbacks = [
            button.callback_data
            for row in markup.inline_keyboard
            for button in row
        ]
        video_callbacks = [item for item in callbacks if item.startswith("yt:video:")]
        self.assertEqual(len(video_callbacks), len(heights))
        self.assertEqual(
            [int(item.rsplit(":", 1)[1]) for item in video_callbacks],
            list(heights),
        )


if __name__ == "__main__":
    unittest.main()
