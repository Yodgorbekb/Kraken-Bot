# TortibOl Bot

TortibOl Bot is an aiogram-based Telegram media downloader. Instagram extraction is accountless: no Meta App ID/Secret, Instagram password, Instagram cookies, session IDs, proxy rotation, or donor-account pool are used.

## Features

- **YouTube:** quality selection and MP3 audio extraction.
- **Instagram public media:** self-hosted Cobalt (optional) → gallery-dl → yt-dlp video fallback. Supports media types that the selected public extractor can access, including public Reels, photo/video posts and mixed carousels.
- **Song recognition:** ShazamIO identifies a sample from a delivered video; SoundCloud results show available originals/remixes. A track can be downloaded only when its uploader enables downloads.
- **Telegram Userbot:** used only for sending large files. Its Telethon StringSession is encrypted in SQLite.
- **Media signature:** delivered media captions include the BOT_USERNAME configured in the environment.
- **Progress:** one hourglass status message, updated no more than once every five seconds.
- **Fair queue:** round-robin scheduling between users, separate lightweight recognition workers, and a bounded disk-space wait.
- **Admin panel:** stats, users, downloads, Userbot, mandatory subscription, channel/admin management, broadcast and Cobalt settings.

## Local setup

Requirements: Python 3.12+, FFmpeg, Node.js 22+ (for full YouTube extraction), and a working network connection.

    cd ~/MAIN/telegram-bot/Downloader_bot
    source .venv/bin/activate
    pip install -r requirements.txt
    python run.py

### Environment variables

Copy .env.example to .env and fill in your Telegram bot and Userbot settings.

    BOT_TOKEN=
    ADMIN_IDS=

    DATABASE_PATH=data/tortibol.sqlite3
    DOWNLOAD_DIR=downloads
    MAX_DOWNLOAD_MB=1800
    MAX_DURATION_MINUTES=240
    BOT_UPLOAD_LIMIT_MB=49

    DOWNLOAD_WORKERS=3
    METADATA_WORKERS=6
    RECOGNITION_WORKERS=4
    MIN_FREE_DISK_MB=512
    DOWNLOAD_WAIT_SECONDS=60

    USERBOT_ENABLED=false
    USERBOT_API_ID=
    USERBOT_API_HASH=
    USERBOT_SESSION=sessions/tortibol_userbot
    USERBOT_MAX_FILE_MB=1900
    USERBOT_CONCURRENCY=2

    SESSION_VAULT_KEY=
    BOT_USERNAME=@TortibOlBot

    COBALT_API_URL=
    COBALT_API_KEY=

SESSION_VAULT_KEY encrypts the Telegram Userbot session stored in SQLite. Keep it stable across restarts and deploys. If blank, the bot derives the key from BOT_TOKEN; changing the bot token then requires Telegram Userbot login again.

BOT_USERNAME is appended to delivered media captions. Change it to the bot's public username.

COBALT_API_URL is optional. Leave it blank to use the direct gallery-dl / yt-dlp public extractors. If you configure Cobalt, use an instance that you own or are explicitly authorized to use. If it requires API authentication, set COBALT_API_KEY in .env/server Variables; do not send the key in a Telegram chat.

## Instagram accountless architecture

No Meta Developer app is required. No Instagram login or cookies are collected.

1. **Self-hosted Cobalt (optional):** used first when configured. Official Cobalt documentation lists Instagram photo and video support, including Reels and multi-item posts.
2. **gallery-dl:** handles public photo posts and mixed photo/video carousels.
3. **yt-dlp fallback:** used for public video/Reel links when gallery-dl produces no media.
4. If an extractor returns some carousel items and fails on another, successfully downloaded public items are retained and the user receives a partial-download warning.

The bot does not use private-account cookies, account pools, rotating proxies, browser sessions, private GraphQL endpoints, or login-required access. Instagram may still return 401/403/429 for public-looking URLs, and Stories/Highlights may require an authenticated Instagram session. Such links are reported as inaccessible rather than bypassed. This is not a guarantee that every Instagram post, Story or Highlight can be downloaded.

### Self-hosted Cobalt

Cobalt's API is not a general public API; its maintainers recommend running your own instance or receiving explicit access from an instance owner. See:

- Project and supported services: https://github.com/imputnet/cobalt
- API request/response documentation: https://github.com/imputnet/cobalt/blob/main/docs/api.md
- Self-hosting guide: https://github.com/imputnet/cobalt/tree/main/docs

Run Cobalt on a server with enough memory and CPU for media processing. Then open the TortibOl bot:

/admin → **Instagram public downloader** → **Cobalt server URL kiritish**

Enter the base URL of your own Cobalt API, for example:

    https://cobalt.example.com

The bot tests the Cobalt root endpoint before saving the URL. It does not automatically deploy Cobalt for you. On a small laptop or a low-memory bot container, running Cobalt in the same container may be too resource-intensive; use a separately managed instance.

## Telegram Userbot

The Telegram Userbot is separate from Instagram. It is used to deliver large files that exceed the Bot API upload limit.

1. Open /admin → **Telegram Userbot**.
2. Choose account login.
3. Enter the phone number in international format.
4. Enter the Telegram code.
5. If Telegram asks for 2FA, enter that password.

Where Telegram permits, the bot deletes incoming login-code/password messages after receipt and does not write their values to application logs. The Telethon StringSession is encrypted in SQLite. Keep USERBOT_API_ID and USERBOT_API_HASH in .env/server Variables; never send them or the session string in chat.

USERBOT_CONCURRENCY controls simultaneous Userbot uploads (default 2). Large video uploads use ffprobe metadata and an FFmpeg thumbnail when available; Telegram FloodWait responses are handled with a bounded retry.

## Admin panel

Open /admin in the bot's private chat.

- **Instagram public downloader:** set, test and remove your self-hosted Cobalt URL.
- **Telegram Userbot:** connect, inspect and disconnect the large-file delivery account.
- **Downloads:** review download statistics and queue state.
- **Subscription / Channels / Admins:** manage access requirements and administrators.
- **Broadcast:** send announcements to bot users.

## Queue and recovery

- Download jobs are scheduled FIFO within each user and round-robin between users, so one user cannot place all other users behind a long batch.
- Song recognition and SoundCloud lookup use a separate lightweight queue.
- Each download reserves a conservative disk estimate instead of reserving twice the maximum configured file size. If disk space does not become available within DOWNLOAD_WAIT_SECONDS, the job fails with a clear message instead of waiting forever.
- At startup, old queued/running database rows are marked failed and stale tortibol-* temporary directories are removed.
- The queues are in-memory and process-local. They do not survive a process crash; stale database rows are recovered on the next start. Multi-replica operation requires a shared job broker and storage.

## Deploying to Railway or another server

Use the included Dockerfile. It installs FFmpeg, Node.js 22 and Python requirements.

For Railway:

1. Deploy using the Dockerfile.
2. Add a persistent volume mounted at /data.
3. Set DATABASE_PATH=/data/tortibol.sqlite3 and DOWNLOAD_DIR=/data/downloads.
4. Copy the same stable SESSION_VAULT_KEY to Railway Variables.
5. Set BOT_TOKEN, ADMIN_IDS, Userbot credentials and BOT_USERNAME.
6. If using Cobalt, set COBALT_API_URL and (when required) COBALT_API_KEY.

Environment variables alone do not persist SQLite data. Without a persistent volume, the Userbot session and admin settings may disappear when the container is replaced. Keep the same volume and encryption key across redeploys.

.gitignore and .dockerignore exclude .env, SQLite databases, downloads, session files and Python caches. Do not commit data/tortibol.sqlite3 or session files to GitHub.

## Current platform coverage

- Implemented: YouTube and Instagram public-media pipelines.
- Not implemented in this version: Facebook, Pinterest, TikTok and Spotify adapters.
- Private Instagram accounts and login-required content are not supported.
