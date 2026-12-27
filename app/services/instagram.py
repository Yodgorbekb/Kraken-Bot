from __future__ import annotations

import logging
import re
import shutil
import subprocess
import sys
import tempfile
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

import yt_dlp

from app.services.instagram_cookies import (
    COOKIE_TEMP_PREFIX,
    ephemeral_cookie_file,
    redact_cookie_secrets,
)

logger = logging.getLogger(__name__)

INSTAGRAM_HOSTS = {
    "instagram.com",
    "www.instagram.com",
    "m.instagram.com",
    "instagr.am",
    "www.instagr.am",
}
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".gif"}
VIDEO_EXTENSIONS = {".mp4", ".m4v", ".mov", ".webm", ".mkv"}
IGNORED_EXTENSIONS = {".part", ".ytdl", ".json", ".description", ".temp"}


class InstagramDownloadError(RuntimeError):
    """A safe Instagram error to show to the user."""


class InstagramAccessError(InstagramDownloadError):
    """The link needs login, is private, or cannot be viewed."""


class InstagramCookieExpiredError(InstagramAccessError):
    """The stored Instagram cookie expired or requires account verification."""

    def __init__(self, message: str, *, reason: str = "expired") -> None:
        super().__init__(message)
        self.reason = reason


class InstagramRateLimitError(InstagramDownloadError):
    """Instagram temporarily rate-limited the request."""


@dataclass(frozen=True, slots=True)
class InstagramInfo:
    url: str
    title: str
    uploader: str
    duration: int | None
    thumbnail: str | None
    available_heights: tuple[int, ...]
    item_count: int
    media_types: tuple[str, ...]
    content_type: str


@dataclass(frozen=True, slots=True)
class InstagramDownloadedMedia:
    paths: tuple[Path, ...]
    work_dir: Path
    warning: str | None = None


def is_instagram_url(url: str) -> bool:
    try:
        parsed = urlsplit(url.strip())
        port = parsed.port
    except ValueError:
        return False
    if parsed.scheme not in {"http", "https"} or parsed.username or parsed.password:
        return False
    if port not in (None, 80, 443):
        return False
    if (parsed.hostname or "").lower() not in INSTAGRAM_HOSTS:
        return False
    parts = [part for part in parsed.path.strip("/").split("/") if part]
    if not parts:
        return False
    first = parts[0].lower()
    if first in {"p", "reel", "reels", "tv", "stories", "share"}:
        return True
    # Instagram's legacy Highlight share links use /s/aGlnaGxpZ2h0...
    return first == "s" and len(parts) > 1 and parts[1].startswith("aGlnaGxpZ2h0")


def _base_options(cookiefile: Path | None = None) -> dict:
    options: dict = {
        "quiet": True,
        "no_warnings": False,
        "ignoreconfig": True,
        "noplaylist": False,
        "cachedir": False,
        "retries": 3,
        "fragment_retries": 3,
        "extractor_retries": 3,
        "socket_timeout": 30,
    }
    if cookiefile is not None:
        options["cookiefile"] = str(cookiefile)
    return options


def _translate_error(exc: Exception, *, used_cookies: bool = False) -> InstagramDownloadError:
    message = str(exc)
    lowered = message.lower()

    challenge_terms = (
        "challenge_required",
        "checkpoint_required",
        "/challenge/",
        "/checkpoint/",
        "feedback_required",
        "two_factor_required",
        "consent_required",
    )
    login_expired_terms = (
        "login required",
        "login_required",
        "you need to log in",
        "sign in to access",
        "not logged in",
        "user not logged in",
        "please log in",
        "accounts/login",
        "401 unauthorized",
        "http error 401",
        "authentication failed",
        "authenticationerror",
        "invalid cookie",
        "cookie expired",
        "cookies have expired",
        "unauthenticated",
    )
    access_terms = (
        "private",
        "empty media response",
        "requested content is not available",
        "not authorized to view",
        "not available to you",
        "restricted video",
        "403 forbidden",
        "http error 403",
    )

    if used_cookies:
        if any(term in lowered for term in challenge_terms):
            return InstagramCookieExpiredError(
                "Instagram akkauntda tasdiqlash (challenge/checkpoint) talab qildi.",
                reason="challenge",
            )
        if any(term in lowered for term in login_expired_terms):
            return InstagramCookieExpiredError(
                "Instagram cookie eskirgan yoki akkaunt sessiyasi tugagan.",
                reason="expired",
            )
        if any(term in lowered for term in access_terms):
            return InstagramAccessError(
                "Instagram bu havolaga kirishni rad etdi. Post yopiq (private), "
                "o'chirilgan yoki akkaunt ko'ra olmaydigan bo'lishi mumkin."
            )
    else:
        if any(
            term in lowered
            for term in (*challenge_terms, *login_expired_terms, *access_terms)
        ):
            return InstagramAccessError(
                "Instagram serveri so'rovni rad etdi (401/403). Bu postda video yo'q degani emas: "
                "Instagram login talab qilayotgan yoki so'rovni vaqtincha cheklayotgan bo'lishi mumkin. "
                "Private yoki login talab qiladigan kontentni bu rejim yuklay olmaydi; ochiq havolani "
                "keyinroq qayta sinab ko'ring."
            )

    if any(
        term in lowered
        for term in (
            "notfounderror",
            "requested user could not be found",
            "requested story could not be found",
            "requested media could not be found",
        )
    ):
        return InstagramAccessError(
            "Instagram foydalanuvchi yoki Story identifikatorini topmadi. "
            "Havola noto'g'ri, Story muddati tugagan yoki akkauntga kirish cheklangan bo'lishi mumkin."
        )
    if any(
        term in lowered
        for term in (
            "rate-limit",
            "rate limit",
            "too many requests",
            "http error 429",
            " 429 ",
            "please wait",
            "temporarily blocked",
        )
    ):
        return InstagramRateLimitError(
            "Instagram vaqtincha so'rovlarni chekladi. Keyinroq qayta urinib ko'ring."
        )
    if "unsupported url" in lowered:
        return InstagramDownloadError(
            "Bu Instagram havola turi hozircha qo'llab-quvvatlanmaydi."
        )
    logger.warning("Instagram extractor error: %s", redact_cookie_secrets(message)[-1500:])
    return InstagramDownloadError(
        "Instagram mediasini olishning imkoni bo'lmadi. "
        "Havola ochiqligini yoki post mavjudligini tekshiring."
    )


def _iter_entries(info: dict) -> list[dict]:
    entries = info.get("entries")
    if entries is None:
        return [info]
    return [entry for entry in entries if isinstance(entry, dict)]


def _entry_media_types(entry: dict) -> set[str]:
    kinds: set[str] = set()
    formats = entry.get("formats") or []
    if any(fmt.get("vcodec") not in (None, "none") for fmt in formats):
        kinds.add("video")

    ext = str(entry.get("ext") or "").lower()
    if f".{ext}" in IMAGE_EXTENSIONS:
        kinds.add("image")
    elif f".{ext}" in VIDEO_EXTENSIONS:
        kinds.add("video")

    for thumb in entry.get("thumbnails") or []:
        thumb_ext = Path(urlsplit(str(thumb.get("url") or "")).path).suffix.lower()
        if thumb_ext in IMAGE_EXTENSIONS:
            kinds.add("image")

    direct_ext = Path(urlsplit(str(entry.get("url") or "")).path).suffix.lower()
    if direct_ext in IMAGE_EXTENSIONS:
        kinds.add("image")
    elif direct_ext in VIDEO_EXTENSIONS:
        kinds.add("video")

    if not kinds and entry.get("thumbnails"):
        kinds.add("image")
    return kinds


def inspect_instagram_url(
    url: str,
    max_duration_minutes: int,
    cookie_text: str | None = None,
) -> InstagramInfo:
    if not is_instagram_url(url):
        raise InstagramDownloadError("Instagram havolasi noto'g'ri.")
    with ExitStack() as stack:
        cookie_path: Path | None = None
        if cookie_text:
            cookie_path = stack.enter_context(
                ephemeral_cookie_file(cookie_text, Path(tempfile.gettempdir()))
            )
        try:
            with yt_dlp.YoutubeDL(
                {**_base_options(cookiefile=cookie_path), "ignoreerrors": False}
            ) as ydl:
                info = ydl.extract_info(url, download=False)
        except Exception as exc:
            raise _translate_error(exc, used_cookies=bool(cookie_text)) from exc

    if not isinstance(info, dict):
        raise InstagramAccessError(
            "Instagram media olinmadi. U o'chirilgan bo'lishi yoki Instagram login/ruxsat talab qilishi mumkin."
        )

    duration = info.get("duration")
    if duration is not None and duration > max_duration_minutes * 60:
        raise InstagramDownloadError(
            f"Media davomiyligi limitdan uzun. Hozirgi limit: {max_duration_minutes} daqiqa."
        )

    entries = _iter_entries(info)
    heights: set[int] = set()
    media_types: set[str] = set()
    for entry in entries:
        media_types.update(_entry_media_types(entry))
        for fmt in entry.get("formats") or []:
            height = fmt.get("height")
            if (
                isinstance(height, int)
                and height > 0
                and fmt.get("vcodec") not in (None, "none")
            ):
                heights.add(height)

    if not media_types:
        media_types.add("unknown")

    content_type = instagram_content_type(url)

    return InstagramInfo(
        url=url,
        title=str(info.get("title") or f"Instagram {content_type}"),
        uploader=str(
            info.get("uploader")
            or info.get("channel")
            or info.get("creator")
            or "Instagram"
        ),
        duration=int(duration) if isinstance(duration, (int, float)) else None,
        thumbnail=info.get("thumbnail"),
        available_heights=tuple(sorted(heights, reverse=True)),
        item_count=max(1, len(entries)),
        media_types=tuple(sorted(media_types)),
        content_type=content_type,
    )


def _natural_sort_key(path: Path, root: Path) -> tuple:
    """Sort gallery-dl filenames in slide order (1, 2, ..., 10), not 1, 10, 2."""
    relative = path.relative_to(root).as_posix()
    parts = re.split(r"(\d+)", relative)
    return tuple(
        (0, int(part)) if part.isdigit() else (1, part.casefold())
        for part in parts
    )


def _collect_media_files(work_dir: Path) -> tuple[Path, ...]:
    files = [
        path
        for path in work_dir.rglob("*")
        if path.is_file()
        and path.suffix.lower() not in IGNORED_EXTENSIONS
        and path.name != ".instagram-cookies.txt"
        and not path.name.startswith(COOKIE_TEMP_PREFIX)
        and path.stat().st_size > 0
    ]
    return tuple(sorted(files, key=lambda item: _natural_sort_key(item, work_dir)))


def instagram_content_type(url: str) -> str:
    path = urlsplit(url).path.lower()
    if "/stories/highlights/" in path or path.startswith("/s/"):
        return "Highlight"
    if "/stories/" in path:
        return "Story"
    if "/reel/" in path or "/reels/" in path:
        return "Reel"
    if "/tv/" in path:
        return "IGTV"
    return "Post"


def _classify_content(url: str) -> str:
    return instagram_content_type(url)


def _download_video_with_ytdlp(
    url: str,
    work_dir: Path,
    max_bytes: int,
    cookiefile: Path | None = None,
) -> tuple[Path, ...]:
    options = {
        **_base_options(cookiefile=cookiefile),
        "noplaylist": False,
        "format": "best[ext=mp4]/bestvideo[ext=mp4]+bestaudio[ext=m4a]/best",
        "outtmpl": str(work_dir / "yt-%(id)s.%(ext)s"),
        "max_filesize": max_bytes,
        "merge_output_format": "mp4",
        "progress_hooks": [
            lambda data: (
                (_ for _ in ()).throw(
                    InstagramDownloadError("Instagram videosi belgilangan hajm limitidan katta.")
                )
                if data.get("status") == "downloading"
                and (
                    int(data.get("downloaded_bytes") or 0) > max_bytes
                    or int(data.get("total_bytes") or data.get("total_bytes_estimate") or 0) > max_bytes
                )
                else None
            )
        ],
    }
    with yt_dlp.YoutubeDL(options) as ydl:
        ydl.download([url])
    return tuple(
        path for path in _collect_media_files(work_dir)
        if path.suffix.lower() in VIDEO_EXTENSIONS
    )


def download_instagram_media(
    url: str,
    height: int | None,
    download_root: Path,
    max_download_mb: int,
    cookie_text: str | None = None,
) -> InstagramDownloadedMedia:
    """Download Instagram items with gallery-dl, then yt-dlp fallback.

    When cookie_text is provided (decrypted in memory from AccountVault), it is
    written solely to an ephemeral 0600 RAM-backed temp file, passed via
    --cookies / cookiefile, and zero-wiped + unlinked before returning.
    """
    if not is_instagram_url(url):
        raise InstagramDownloadError("Instagram havolasi noto'g'ri.")
    work_dir = Path(tempfile.mkdtemp(prefix="tortibol-instagram-", dir=download_root))
    max_bytes = max_download_mb * 1024 * 1024
    used_cookies = bool(cookie_text)

    try:
        with ExitStack() as stack:
            cookie_path: Path | None = None
            if cookie_text:
                cookie_path = stack.enter_context(
                    ephemeral_cookie_file(cookie_text, download_root)
                )

            command = [
                sys.executable,
                "-m",
                "gallery_dl",
                "--config-ignore",
                "--no-input",
                "--no-colors",
                "--quiet",
                "--no-skip",
                "--no-part",
                "--retries",
                "2",
                "--http-timeout",
                "30",
                "--filesize-max",
                f"{max_download_mb}M",
                "--directory",
                str(work_dir),
            ]
            if cookie_path is not None:
                command.extend(["--cookies", str(cookie_path)])
            command.append(url)

            result = subprocess.run(
                command,
                capture_output=True,
                text=True,
                timeout=300,
                check=False,
            )
            details = "\n".join(
                part.strip()
                for part in (result.stdout, result.stderr)
                if part and part.strip()
            )
            safe_details = redact_cookie_secrets(details)
            paths = _collect_media_files(work_dir)
            warning = None
            used_ytdlp_fallback = False
            fallback_error: Exception | None = None

            if result.returncode != 0 and not paths:
                # yt-dlp's Instagram extractor is a video fallback, not a
                # photo/carousel extractor. Calling it for /p/ links produces
                # the misleading "There is no video in this post" error for
                # perfectly normal photo posts. Keep it for explicit video/story paths.
                if instagram_content_type(url) in {"Reel", "IGTV", "Story"}:
                    try:
                        if cookie_path is not None:
                            fallback_paths = _download_video_with_ytdlp(
                                url,
                                work_dir,
                                max_bytes,
                                cookiefile=cookie_path,
                            )
                        else:
                            fallback_paths = _download_video_with_ytdlp(
                                url,
                                work_dir,
                                max_bytes,
                            )
                        paths = tuple(
                            path for path in fallback_paths
                            if path.stat().st_size > 0
                            and path.suffix.lower() in VIDEO_EXTENSIONS
                        )
                        used_ytdlp_fallback = bool(paths)
                    except Exception as fallback_exc:
                        fallback_error = fallback_exc
                        logger.info(
                            "Instagram video fallback unavailable (%s).",
                            type(fallback_exc).__name__,
                        )

            if result.returncode != 0 and not paths:
                logger.warning(
                    "gallery-dl exit=%s for Instagram %s (cookies=%s): %s",
                    result.returncode,
                    _classify_content(url),
                    used_cookies,
                    safe_details[-1200:],
                )
                primary_err = _translate_error(
                    RuntimeError(safe_details or "gallery-dl failed"),
                    used_cookies=used_cookies,
                )
                if (
                    used_cookies
                    and not isinstance(primary_err, InstagramCookieExpiredError)
                    and fallback_error is not None
                ):
                    secondary_err = _translate_error(fallback_error, used_cookies=True)
                    if isinstance(secondary_err, InstagramCookieExpiredError):
                        raise secondary_err from fallback_error
                raise primary_err

            if not paths:
                raise InstagramAccessError(
                    "Instagram media olinmadi. Post mavjudligini va ruxsatlarni tekshiring."
                )

            sizes = [path.stat().st_size for path in paths]
            if any(size > max_bytes for size in sizes) or sum(sizes) > max_bytes:
                raise InstagramDownloadError(
                    "Instagram media hajmi belgilangan umumiy limitdan katta."
                )

            if result.returncode != 0 and not used_ytdlp_fallback:
                warning = (
                    "Instagram ayrim carousel slaydlarini bermadi. "
                    "Quyida muvaffaqiyatli yuklangan ochiq elementlar yuborildi."
                )
                logger.warning(
                    "Instagram partial download: type=%s items=%s cookies=%s error=%s",
                    _classify_content(url),
                    len(paths),
                    used_cookies,
                    safe_details[-1000:],
                )

            logger.info(
                "Instagram download complete: type=%s items=%s size_mb=%.2f cookies=%s partial=%s",
                _classify_content(url),
                len(paths),
                sum(sizes) / (1024 * 1024),
                used_cookies,
                bool(warning),
            )
            return InstagramDownloadedMedia(paths=paths, work_dir=work_dir, warning=warning)

    except subprocess.TimeoutExpired as exc:
        shutil.rmtree(work_dir, ignore_errors=True)
        raise InstagramDownloadError(
            "Instagram yuklashi 5 daqiqalik vaqt limitiga yetdi. Keyinroq qayta urinib ko'ring."
        ) from exc
    except InstagramDownloadError:
        shutil.rmtree(work_dir, ignore_errors=True)
        raise
    except Exception as exc:
        shutil.rmtree(work_dir, ignore_errors=True)
        raise _translate_error(exc, used_cookies=used_cookies) from exc
