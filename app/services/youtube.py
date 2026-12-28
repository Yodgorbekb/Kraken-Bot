from __future__ import annotations

import logging
import os
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

import yt_dlp

logger = logging.getLogger(__name__)

YOUTUBE_HOSTS = {
    "youtube.com",
    "www.youtube.com",
    "m.youtube.com",
    "youtu.be",
    "www.youtu.be",
    "music.youtube.com",
}


class MediaDownloadError(RuntimeError):
    """A safe, user-displayable download error."""


class DownloadLimitExceeded(MediaDownloadError):
    """Raised when a download exceeds the configured size limit."""


class LiveStreamError(MediaDownloadError):
    """Raised when a YouTube URL points to a live stream."""


class CookieRequiredError(MediaDownloadError):
    """Raised when YouTube requires cookies or age/bot verification."""


class FormatUnavailableError(MediaDownloadError):
    """Raised when requested formats or codecs are unavailable."""


@dataclass(frozen=True, slots=True)
class VideoInfo:
    url: str
    title: str
    uploader: str
    duration: int | None
    thumbnail: str | None
    available_heights: tuple[int, ...]
    is_live: bool = False


@dataclass(frozen=True, slots=True)
class DownloadedMedia:
    path: Path
    work_dir: Path


def is_youtube_url(url: str) -> bool:
    try:
        parsed = urlsplit(url.strip())
        port = parsed.port
    except ValueError:
        return False

    if parsed.scheme not in {"http", "https"}:
        return False
    if parsed.username or parsed.password:
        return False
    if port not in (None, 80, 443):
        return False

    return (parsed.hostname or "").lower() in YOUTUBE_HOSTS


def has_ffmpeg() -> bool:
    return bool(shutil.which("ffmpeg"))


def _resolve_cookie_file(cookie_file: str | Path | None = None) -> str | None:
    candidates: list[Path] = []
    if cookie_file:
        candidates.append(Path(cookie_file))
    env_path = os.getenv("YOUTUBE_COOKIES_FILE", "").strip()
    if env_path:
        candidates.append(Path(env_path))
    candidates.extend([
        Path("cookies/youtube.txt"),
        Path("data/youtube_cookies.txt"),
    ])
    for path in candidates:
        try:
            if path.is_file() and path.stat().st_size > 0:
                return str(path)
        except OSError:
            continue
    return None


def _base_options(
    *,
    player_client: str | None = None,
    cookie_file: str | None = None,
) -> dict:
    options = {
        "quiet": True,
        "no_warnings": False,
        "ignoreconfig": True,
        "noplaylist": True,
        "cachedir": False,
        "retries": 3,
        "fragment_retries": 3,
        "file_access_retries": 3,
        "extractor_retries": 3,
        "socket_timeout": 30,
        "concurrent_fragment_downloads": 4,
    }

    if cookie_file:
        options["cookiefile"] = cookie_file

    if player_client:
        options["extractor_args"] = {
            "youtube": {
                "player_client": [player_client],
            }
        }

    # yt-dlp currently needs a JavaScript runtime for complete YouTube extraction.
    # Deno is preferred; Node 22+ is a supported alternative.
    if shutil.which("deno"):
        options["js_runtimes"] = {"deno": {}}
    elif shutil.which("node"):
        options["js_runtimes"] = {"node": {}}
        logger.info("yt-dlp JavaScript runtime: Node.js")
    else:
        logger.warning(
            "No Deno or Node.js runtime found. YouTube may return incomplete formats."
        )

    return options


def _classify_yt_dlp_error(exc: Exception, *, context: str) -> MediaDownloadError:
    if isinstance(exc, MediaDownloadError):
        return exc
    msg = str(exc).lower()
    if any(k in msg for k in ("live event will begin", "is live", "livestream", "premieres in")):
        return LiveStreamError(
            "Jonli efir (live stream) hozircha yuklab olinmaydi."
        )
    if any(k in msg for k in (
        "sign in to confirm you’re not a bot",
        "sign in to confirm you're not a bot",
        "cookies",
        "age-restricted",
        "members-only",
        "login required",
        "private video",
    )):
        return CookieRequiredError(
            "YouTube bu video uchun cookie yoki avtorizatsiya so'rayapti."
        )
    if any(k in msg for k in (
        "requested format is not available",
        "no video formats found",
        "format is not available",
    )):
        return FormatUnavailableError(
            "Tanlangan format yoki kodek YouTube'da hozir mavjud emas."
        )
    if context == "inspect":
        return MediaDownloadError(
            "YouTube ma'lumotini olish imkoni bo'lmadi. Keyinroq qayta urinib ko'ring."
        )
    if context == "audio":
        return MediaDownloadError(
            "Audioni ajratib olishda xatolik yuz berdi. FFmpeg o'rnatilganini tekshiring."
        )
    return MediaDownloadError(
        "Videoni yuklab olishda xatolik yuz berdi. Havolani qayta yuborib ko'ring."
    )


def _extract_info_with_fallback(url: str, cookie_file: str | None) -> dict:
    clients: list[tuple[str | None, str | None]] = [
        (None, None),
        ("android", None),
        ("web", None),
    ]
    if cookie_file:
        # Serverda anonim so'rovlar bloklanadi: avval cookie bilan urinamiz.
        clients[:0] = [(None, cookie_file), ("web", cookie_file)]

    last_exc: Exception | None = None
    for client, cfile in clients:
        options = {
            **_base_options(player_client=client, cookie_file=cfile),
            "skip_download": True,
        }
        try:
            with yt_dlp.YoutubeDL(options) as ydl:
                info = ydl.extract_info(url, download=False)
            if info:
                return info
        except Exception as exc:
            last_exc = exc
            logger.warning(
                "YouTube inspect attempt failed (client=%s, cookies=%s): %s",
                client or "default",
                bool(cfile),
                exc,
            )
            classified = _classify_yt_dlp_error(exc, context="inspect")
            if isinstance(classified, LiveStreamError):
                raise classified from exc

    if last_exc is not None:
        raise _classify_yt_dlp_error(last_exc, context="inspect") from last_exc
    raise MediaDownloadError("YouTube ma'lumotini olish imkoni bo'lmadi.")


def inspect_youtube_url(
    url: str,
    max_duration_minutes: int,
    cookie_file: str | Path | None = None,
) -> VideoInfo:
    if not is_youtube_url(url):
        raise MediaDownloadError("Hozircha faqat YouTube havolalari qo'llab-quvvatlanadi.")

    resolved_cookie = _resolve_cookie_file(cookie_file)
    info = _extract_info_with_fallback(url, resolved_cookie)

    if not info or info.get("_type") in {"playlist", "multi_video"}:
        raise MediaDownloadError("Hozircha bitta video havolasini yuboring.")

    is_live = bool(info.get("is_live")) or info.get("live_status") in {"is_live", "is_upcoming"}
    if is_live:
        raise LiveStreamError("Jonli efir (live stream) hozircha yuklab olinmaydi.")

    duration = info.get("duration")
    if duration is not None and duration > max_duration_minutes * 60:
        raise MediaDownloadError(
            f"Video davomiyligi limitdan uzun. Hozirgi limit: {max_duration_minutes} daqiqa."
        )

    heights = {
        item.get("height")
        for item in info.get("formats") or []
        if isinstance(item.get("height"), int)
        and item.get("height") > 0
        and item.get("vcodec") not in (None, "none")
    }

    if not heights:
        raise FormatUnavailableError(
            "YouTube video formatlari topilmadi. Birozdan keyin qayta urinib ko'ring."
        )

    available_heights = tuple(sorted(heights, reverse=True))

    return VideoInfo(
        url=url,
        title=str(info.get("title") or "YouTube video"),
        uploader=str(info.get("uploader") or info.get("channel") or "Noma'lum kanal"),
        duration=int(duration) if isinstance(duration, (int, float)) else None,
        thumbnail=info.get("thumbnail"),
        available_heights=available_heights,
        is_live=is_live,
    )


def _progress_hook(max_bytes: int):
    def hook(data: dict) -> None:
        if data.get("status") != "downloading":
            return

        downloaded = int(data.get("downloaded_bytes") or 0)
        total = int(data.get("total_bytes") or data.get("total_bytes_estimate") or 0)
        if downloaded > max_bytes or total > max_bytes:
            raise DownloadLimitExceeded("Fayl belgilangan hajm limitidan katta.")

    return hook


def _find_file(work_dir: Path, expected_ext: str | None = None) -> Path:
    ignored = {".part", ".ytdl", ".json", ".jpg", ".webp", ".png"}
    files = [
        item for item in work_dir.iterdir()
        if item.is_file()
        and item.suffix.lower() not in ignored
        and (expected_ext is None or item.suffix.lower() == expected_ext)
    ]
    if not files:
        raise MediaDownloadError("Yuklangan media fayli topilmadi.")
    return max(files, key=lambda item: item.stat().st_size)


def _clear_partial_files(work_dir: Path) -> None:
    for item in work_dir.iterdir():
        if item.is_file():
            item.unlink(missing_ok=True)


def _build_video_format_selector(height: int, *, ffmpeg_available: bool) -> str:
    if ffmpeg_available:
        return (
            f"bestvideo[height<={height}][vcodec^=avc1]+bestaudio[acodec^=mp4a]/"
            f"best[height<={height}][vcodec^=avc1][acodec^=mp4a]/"
            f"bestvideo[height<={height}]+bestaudio/"
            f"best[height<={height}]/best"
        )
    return (
        f"best[height<={height}][ext=mp4][vcodec^=avc1][acodec^=mp4a]/"
        f"best[height<={height}][ext=mp4]/"
        f"best[height<={height}]/best"
    )


def download_youtube_video(
    url: str,
    height: int,
    download_root: Path,
    max_download_mb: int,
    cookie_file: str | Path | None = None,
) -> DownloadedMedia:
    if not is_youtube_url(url):
        raise MediaDownloadError("Noto'g'ri YouTube havolasi.")

    work_dir = Path(tempfile.mkdtemp(prefix="tortibol-", dir=download_root))
    max_bytes = max_download_mb * 1024 * 1024
    ffmpeg_ok = has_ffmpeg()
    resolved_cookie = _resolve_cookie_file(cookie_file)

    attempts: list[tuple[str | None, str | None]] = [
        (None, None),
        ("android", None),
        ("web", None),
    ]
    if resolved_cookie:
        # Serverda anonim so'rovlar bloklanadi: avval cookie bilan urinamiz.
        attempts[:0] = [(None, resolved_cookie), ("web", resolved_cookie)]

    last_exc: Exception | None = None
    for client, cfile in attempts:
        _clear_partial_files(work_dir)
        options = {
            **_base_options(player_client=client, cookie_file=cfile),
            "format": _build_video_format_selector(height, ffmpeg_available=ffmpeg_ok),
            "outtmpl": str(work_dir / "%(title).120B-%(id)s.%(ext)s"),
            "max_filesize": max_bytes,
            "progress_hooks": [_progress_hook(max_bytes)],
            "overwrites": True,
        }
        if ffmpeg_ok:
            options["merge_output_format"] = "mp4"
            options["postprocessor_args"] = {
                "Merger+ffmpeg_o": ["-movflags", "+faststart"],
            }
        try:
            with yt_dlp.YoutubeDL(options) as ydl:
                ydl.download([url])

            expected_ext = ".mp4" if ffmpeg_ok else None
            path = _find_file(work_dir, expected_ext=expected_ext) if expected_ext else _find_file(work_dir)
            if not path.exists() or path.stat().st_size == 0:
                raise MediaDownloadError("Yuklangan video fayli bo'sh.")
            if path.stat().st_size > max_bytes:
                raise DownloadLimitExceeded("Yakuniy fayl belgilangan hajm limitidan katta.")
            return DownloadedMedia(path=path, work_dir=work_dir)
        except Exception as exc:
            last_exc = exc
            logger.warning(
                "YouTube video download attempt failed (height=%sp, client=%s, cookies=%s): %s",
                height,
                client or "default",
                bool(cfile),
                exc,
            )
            if isinstance(exc, (DownloadLimitExceeded, LiveStreamError)):
                shutil.rmtree(work_dir, ignore_errors=True)
                raise

    shutil.rmtree(work_dir, ignore_errors=True)
    if last_exc is not None:
        raise _classify_yt_dlp_error(last_exc, context="video") from last_exc
    raise MediaDownloadError(
        "Videoni yuklab olishda xatolik yuz berdi. Havolani qayta yuborib ko'ring."
    )


def download_youtube_audio(
    url: str,
    download_root: Path,
    max_download_mb: int,
    cookie_file: str | Path | None = None,
) -> DownloadedMedia:
    if not is_youtube_url(url):
        raise MediaDownloadError("Noto'g'ri YouTube havolasi.")

    if not has_ffmpeg():
        raise MediaDownloadError(
            "Audioni MP3 formatga ajratish uchun FFmpeg o'rnatilmagan."
        )

    work_dir = Path(tempfile.mkdtemp(prefix="tortibol-audio-", dir=download_root))
    max_bytes = max_download_mb * 1024 * 1024
    resolved_cookie = _resolve_cookie_file(cookie_file)

    attempts: list[tuple[str | None, str | None]] = [
        (None, None),
        ("android", None),
        ("web", None),
    ]
    if resolved_cookie:
        # Serverda anonim so'rovlar bloklanadi: avval cookie bilan urinamiz.
        attempts[:0] = [(None, resolved_cookie), ("web", resolved_cookie)]

    last_exc: Exception | None = None
    for client, cfile in attempts:
        _clear_partial_files(work_dir)
        options = {
            **_base_options(player_client=client, cookie_file=cfile),
            "format": "bestaudio/best",
            "outtmpl": str(work_dir / "%(title).120B-%(id)s.%(ext)s"),
            "max_filesize": max_bytes,
            "progress_hooks": [_progress_hook(max_bytes)],
            "overwrites": True,
            "postprocessors": [
                {
                    "key": "FFmpegExtractAudio",
                    "preferredcodec": "mp3",
                    "preferredquality": "192",
                }
            ],
        }
        try:
            with yt_dlp.YoutubeDL(options) as ydl:
                ydl.download([url])

            path = _find_file(work_dir, expected_ext=".mp3")
            if not path.exists() or path.stat().st_size == 0:
                raise MediaDownloadError("Yuklangan audio fayli bo'sh.")
            if path.stat().st_size > max_bytes:
                raise DownloadLimitExceeded("Audio fayli belgilangan hajm limitidan katta.")
            return DownloadedMedia(path=path, work_dir=work_dir)
        except Exception as exc:
            last_exc = exc
            logger.warning(
                "YouTube audio download attempt failed (client=%s, cookies=%s): %s",
                client or "default",
                bool(cfile),
                exc,
            )
            if isinstance(exc, (DownloadLimitExceeded, LiveStreamError)):
                shutil.rmtree(work_dir, ignore_errors=True)
                raise

    shutil.rmtree(work_dir, ignore_errors=True)
    if last_exc is not None:
        raise _classify_yt_dlp_error(last_exc, context="audio") from last_exc
    raise MediaDownloadError(
        "Audioni ajratib olishda xatolik yuz berdi. FFmpeg o'rnatilganini tekshiring."
    )
