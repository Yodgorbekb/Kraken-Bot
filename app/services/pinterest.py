from __future__ import annotations

import logging
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

import yt_dlp

logger = logging.getLogger(__name__)

PINTEREST_HOSTS = {
    "pinterest.com",
    "www.pinterest.com",
    "m.pinterest.com",
    "pin.it",
    "www.pin.it",
}

PINTEREST_HOSTS.update({
    f"{cc}.pinterest.com"
    for cc in (
        "ar", "at", "au", "be", "br", "ca", "ch", "cl", "co", "cz", "de",
        "dk", "es", "fi", "fr", "gr", "hk", "hu", "id", "ie", "in", "it",
        "jp", "kr", "mx", "my", "nl", "no", "nz", "pe", "ph", "pl", "pt",
        "ro", "ru", "se", "sg", "sk", "th", "tr", "tw", "uk", "vn", "za",
    )
})

IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".gif"}
VIDEO_EXTENSIONS = {".mp4", ".m4v", ".mov", ".webm", ".mkv"}
IGNORED_EXTENSIONS = {".part", ".ytdl", ".json", ".description", ".temp"}


class PinterestDownloadError(RuntimeError):
    """Safe Pinterest error to display to the user."""


class PinterestAccessError(PinterestDownloadError):
    """Raised when a Pinterest URL is private, restricted, or unavailable."""


@dataclass(frozen=True, slots=True)
class PinterestInfo:
    url: str
    title: str
    uploader: str
    duration: int | None
    thumbnail: str | None
    content_type: str


@dataclass(frozen=True, slots=True)
class PinterestDownloadedMedia:
    paths: tuple[Path, ...]
    work_dir: Path
    warning: str | None = None


def is_pinterest_url(url: str) -> bool:
    try:
        parsed = urlsplit(url.strip())
        port = parsed.port
    except ValueError:
        return False

    if parsed.scheme not in {"http", "https"} or parsed.username or parsed.password:
        return False
    if port not in (None, 80, 443):
        return False

    host = (parsed.hostname or "").lower()
    if host not in PINTEREST_HOSTS:
        return False

    parts = [part for part in parsed.path.strip("/").split("/") if part]
    if host in {"pin.it", "www.pin.it"}:
        return len(parts) >= 1

    if not parts:
        return False
    path_l = parsed.path.lower()
    if "/pin/" in path_l or path_l.startswith("/pin/"):
        return True
    if parts[0] in {"pin", "sent"} and len(parts) >= 2:
        return True
    return False


def pinterest_content_type(url: str) -> str:
    host = (urlsplit(url).hostname or "").lower()
    if host in {"pin.it", "www.pin.it"}:
        return "Short Pin"
    return "Pin"


def _natural_sort_key(path: Path, root: Path) -> tuple:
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
        and path.stat().st_size > 0
    ]
    return tuple(sorted(files, key=lambda item: _natural_sort_key(item, work_dir)))


def _translate_error(exc: Exception) -> PinterestDownloadError:
    message = str(exc)
    lowered = message.lower()

    access_terms = (
        "log in",
        "login required",
        "private",
        "unavailable",
        "not authorized",
        "401 unauthorized",
        "403 forbidden",
        "404 not found",
    )
    if any(term in lowered for term in access_terms):
        return PinterestAccessError(
            "Pinterest bu havolaga cookiesiz kirishga ruxsat bermadi yoki Pin topilmadi. "
            "Havola ochiq (public) ekanligini tekshiring."
        )

    logger.warning("Pinterest extractor error: %s", message[-1200:])
    return PinterestDownloadError(
        "Pinterest mediasini yuklab olishning imkoni bo'lmadi."
    )


def _download_with_ytdlp(url: str, work_dir: Path, max_bytes: int) -> tuple[Path, ...]:
    options = {
        "quiet": True,
        "no_warnings": True,
        "ignoreconfig": True,
        "noplaylist": True,
        "cachedir": False,
        "retries": 3,
        "fragment_retries": 3,
        "socket_timeout": 30,
        "format": "best[ext=mp4]/bestvideo[ext=mp4]+bestaudio[ext=m4a]/best",
        "outtmpl": str(work_dir / "pin-%(id)s.%(ext)s"),
        "max_filesize": max_bytes,
        "merge_output_format": "mp4",
    }
    if shutil.which("ffmpeg"):
        options["postprocessor_args"] = {
            "Merger+ffmpeg_o": ["-movflags", "+faststart"],
        }
    with yt_dlp.YoutubeDL(options) as ydl:
        ydl.download([url])
    return _collect_media_files(work_dir)


def _download_with_gallery_dl(url: str, work_dir: Path, max_download_mb: int) -> tuple[Path, ...]:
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
        url,
    ]
    result = subprocess.run(
        command,
        capture_output=True,
        text=True,
        timeout=240,
        check=False,
    )
    paths = _collect_media_files(work_dir)
    if result.returncode != 0 and not paths:
        details = "\n".join(
            part.strip() for part in (result.stdout, result.stderr) if part and part.strip()
        )
        raise RuntimeError(details or f"gallery-dl exited with {result.returncode}")
    return paths


def download_pinterest_media(
    url: str,
    download_root: Path,
    max_download_mb: int,
) -> PinterestDownloadedMedia:
    """Download public Pinterest media without cookies (gallery-dl first, yt-dlp fallback)."""
    if not is_pinterest_url(url):
        raise PinterestDownloadError("Pinterest havolasi noto'g'ri.")

    work_dir = Path(tempfile.mkdtemp(prefix="tortibol-pinterest-", dir=download_root))
    max_bytes = max_download_mb * 1024 * 1024
    last_error: Exception | None = None

    try:
        paths: tuple[Path, ...] = ()
        try:
            paths = _download_with_gallery_dl(url, work_dir, max_download_mb)
        except Exception as exc:
            last_error = exc
            logger.info("Pinterest gallery-dl attempt failed (%s); trying yt-dlp.", type(exc).__name__)

        if not paths:
            try:
                paths = _download_with_ytdlp(url, work_dir, max_bytes)
            except Exception as exc:
                last_error = exc
                logger.info("Pinterest yt-dlp attempt failed (%s).", type(exc).__name__)

        if not paths:
            if last_error is not None:
                raise _translate_error(last_error) from last_error
            raise PinterestAccessError(
                "Pinterest mediasini cookiesiz olib bo'lmadi."
            )

        sizes = [path.stat().st_size for path in paths]
        if any(size > max_bytes for size in sizes) or sum(sizes) > max_bytes:
            raise PinterestDownloadError(
                "Pinterest media hajmi belgilangan limitdan katta."
            )

        return PinterestDownloadedMedia(paths=paths, work_dir=work_dir)
    except PinterestDownloadError:
        shutil.rmtree(work_dir, ignore_errors=True)
        raise
    except Exception as exc:
        shutil.rmtree(work_dir, ignore_errors=True)
        raise _translate_error(exc) from exc
