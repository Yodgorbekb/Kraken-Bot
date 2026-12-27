from __future__ import annotations

import logging
import re
import shutil
import subprocess
import sys
import tempfile
from contextlib import nullcontext
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

import html
from urllib.parse import parse_qs, urljoin

import requests
import yt_dlp

from app.services.instagram_cookies import DEFAULT_USER_AGENT, ephemeral_cookie_file
from app.services.facebook_cookies import cookie_map
from app.services.facebook_page import extract_media

logger = logging.getLogger(__name__)

FACEBOOK_HOSTS = {
    "facebook.com",
    "www.facebook.com",
    "m.facebook.com",
    "mbasic.facebook.com",
    "web.facebook.com",
    "fb.watch",
    "www.fb.watch",
}

IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".gif"}
VIDEO_EXTENSIONS = {".mp4", ".m4v", ".mov", ".webm", ".mkv"}
IGNORED_EXTENSIONS = {".part", ".ytdl", ".json", ".description", ".temp"}


class FacebookDownloadError(RuntimeError):
    """Safe Facebook error to display to the user."""


class FacebookAccessError(FacebookDownloadError):
    """Raised when a Facebook URL is private, restricted, or requires login."""


@dataclass(frozen=True, slots=True)
class FacebookInfo:
    url: str
    title: str
    uploader: str
    duration: int | None
    thumbnail: str | None
    content_type: str


@dataclass(frozen=True, slots=True)
class FacebookDownloadedMedia:
    paths: tuple[Path, ...]
    work_dir: Path
    warning: str | None = None


def is_facebook_url(url: str) -> bool:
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
    if host not in FACEBOOK_HOSTS:
        return False

    if host in {"fb.watch", "www.fb.watch"}:
        parts = [part for part in parsed.path.strip("/").split("/") if part]
        return len(parts) >= 1

    path_l = parsed.path.lower()
    markers = (
        "/watch",
        "/reel/",
        "/reels/",
        "/share/",
        "/videos/",
        "/video.php",
        "/story.php",
        "/permalink.php",
        "/posts/",
        "/photo",
        "/video/",
        "/stories/",
    )
    return any(marker in path_l for marker in markers)


def facebook_content_type(url: str) -> str:
    path = urlsplit(url).path.lower()
    host = (urlsplit(url).hostname or "").lower()
    if host in {"fb.watch", "www.fb.watch"}:
        return "Watch"
    if "/stories/" in path:
        return "Story"
    if "/reel/" in path or "/reels/" in path:
        return "Reel"
    if "/watch" in path or "/videos/" in path or "video.php" in path:
        return "Video"
    if "/photo" in path:
        return "Photo"
    return "Post"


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


def _translate_error(exc: Exception) -> FacebookDownloadError:
    message = str(exc)
    lowered = message.lower()

    access_terms = (
        "log in",
        "login required",
        "must log in",
        "private",
        "unavailable",
        "not authorized",
        "401 unauthorized",
        "403 forbidden",
        "checkpoint",
    )
    if any(term in lowered for term in access_terms):
        return FacebookAccessError(
            "Facebook bu havolaga kirishga ruxsat bermadi. "
            "Post yopiq (private), guruh ichida yoki login talab qiladigan bo'lishi mumkin."
        )

    logger.warning("Facebook extractor error: %s", message[-1200:])
    return FacebookDownloadError(
        "Facebook mediasini yuklab olishning imkoni bo'lmadi. "
        "Havola ochiq (public) ekanligini tekshiring."
    )


def _download_with_ytdlp(url: str, work_dir: Path, max_bytes: int, cookiefile: Path | None = None) -> tuple[Path, ...]:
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
        "outtmpl": str(work_dir / "fb-%(id)s.%(ext)s"),
        "max_filesize": max_bytes,
        "merge_output_format": "mp4",
    }
    if shutil.which("ffmpeg"):
        options["postprocessor_args"] = {
            "Merger+ffmpeg_o": ["-movflags", "+faststart"],
        }
    if cookiefile is not None:
        options["cookiefile"] = str(cookiefile)
    with yt_dlp.YoutubeDL(options) as ydl:
        ydl.download([url])
    return _collect_media_files(work_dir)


def _download_with_gallery_dl(url: str, work_dir: Path, max_download_mb: int, cookiefile: Path | None = None) -> tuple[Path, ...]:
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
    if cookiefile is not None:
        command.extend(["--cookies", str(cookiefile), "-o", "cookies-update=false"])
    command.append(url)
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


def _browser_get(url: str, cookie_text: str | None) -> tuple[str, requests.Response]:
    """Redirectlarni qo'lda kuzatadi: cookie faqat facebook.com'ga yuboriladi."""
    for _ in range(6):
        headers = {
            "User-Agent": DEFAULT_USER_AGENT,
            "Accept": "text/html,application/xhtml+xml",
            "Accept-Language": "en-US,en;q=0.9",
            "Sec-Fetch-Mode": "navigate",
            "Sec-Fetch-Site": "none",
        }
        host = (urlsplit(url).hostname or "").lower()
        if cookie_text and urlsplit(url).scheme == "https" and (
            host == "facebook.com" or host.endswith(".facebook.com")
        ):
            headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in cookie_map(cookie_text).items())
        response = requests.get(url, headers=headers, timeout=20, allow_redirects=False)
        location = response.headers.get("Location")
        if not location:
            return url, response
        target = urljoin(url, location)
        parsed = urlsplit(target)
        if parsed.path.startswith(("/login", "/checkpoint")):
            return url, response
        if (parsed.hostname or "").lower() not in FACEBOOK_HOSTS:
            return url, response
        url = target
    raise FacebookDownloadError("Facebook havolasi juda ko'p marta yo'naltirildi.")


def resolve_facebook_url(url: str, cookie_text: str | None = None) -> str:
    """/share/ va fb.watch qisqa havolalarini haqiqiy manzilga aylantiradi."""
    parsed = urlsplit(url)
    if "/share/" not in parsed.path and not (parsed.hostname or "").endswith("fb.watch"):
        return url
    try:
        final, _ = _browser_get(url, cookie_text)
    except requests.RequestException:
        return url
    # login.php?next=... bo'lsa, asl manzilni olamiz
    nested = parse_qs(urlsplit(final).query).get("next", [""])[0]
    final = nested if is_facebook_url(nested) else final
    return final if is_facebook_url(final) else url


def _save_cdn_file(url: str, target: Path, limit: int) -> int:
    """Faqat Facebook CDN'idan, cookie'siz yuklaydi. Qaytadi: baytlar soni."""
    parsed = urlsplit(url)
    if parsed.scheme != "https" or not (parsed.hostname or "").endswith(".fbcdn.net"):
        return 0
    size = 0
    with requests.get(url, timeout=60, stream=True, allow_redirects=False) as response:
        if response.status_code != 200:
            return 0
        with target.open("wb") as output:
            for chunk in response.iter_content(256 * 1024):
                size += len(chunk)
                if size > limit:
                    raise FacebookDownloadError("Facebook media hajmi belgilangan limitdan katta.")
                output.write(chunk)
    return size


def _download_from_page(url: str, work_dir: Path, cookie_text: str | None, max_bytes: int) -> tuple[Path, ...]:
    """Story va rasmli postlar: sahifadagi JSON orqali."""
    if facebook_content_type(url) not in {"Story", "Post", "Photo"}:
        return ()
    final, response = _browser_get(url, cookie_text)
    if response.status_code != 200:
        logger.info("Facebook page returned HTTP %s.", response.status_code)
        return ()
    items = extract_media(final, response.text)
    logger.info("Facebook page parser: %s media (cookies=%s).", len(items), bool(cookie_text))
    paths: list[Path] = []
    total = 0
    for index, item in enumerate(items, start=1):
        target = work_dir / f"fb-{index:02d}{'.mp4' if item.kind == 'video' else '.jpg'}"
        size = _save_cdn_file(item.url, target, max_bytes - total)
        if size:
            total += size
            paths.append(target)
    return tuple(paths)


def _download_post_image(url: str, work_dir: Path, cookie_text: str | None, max_bytes: int) -> tuple[Path, ...]:
    """Oxirgi chora: rasmli post sahifasidagi og:image rasmini oladi."""
    path = urlsplit(url).path.lower()
    if not any(mark in path for mark in ("/posts/", "/permalink", "/story.php")):
        return ()
    _, response = _browser_get(url, cookie_text)
    if response.status_code != 200:
        return ()
    meta = dict(re.findall(r'<meta property="og:(type|image)" content="([^"]+)"', response.text))
    image_url = html.unescape(meta.get("image", ""))
    host = (urlsplit(image_url).hostname or "").lower()
    if meta.get("type", "").startswith("video") or not host.endswith(".fbcdn.net"):
        return ()
    image = requests.get(image_url, timeout=30, stream=True, allow_redirects=False)
    content_type = image.headers.get("Content-Type", "")
    if image.status_code != 200 or not content_type.startswith("image/"):
        return ()
    target = work_dir / ("fb-post.png" if "png" in content_type else "fb-post.jpg")
    size = 0
    with target.open("wb") as output:
        for chunk in image.iter_content(256 * 1024):
            size += len(chunk)
            if size > max_bytes:
                raise FacebookDownloadError("Facebook media hajmi belgilangan limitdan katta.")
            output.write(chunk)
    return (target,) if size else ()


def download_facebook_media(
    url: str,
    download_root: Path,
    max_download_mb: int,
    cookie_text: str | None = None,
) -> FacebookDownloadedMedia:
    """Avval resolve, so'ng yt-dlp → gallery-dl → post rasmi.

    cookie_text berilsa, u vaqtinchalik 0600 faylda ishlatiladi va darhol o'chiriladi.
    """
    if not is_facebook_url(url):
        raise FacebookDownloadError("Facebook havolasi noto'g'ri.")

    work_dir = Path(tempfile.mkdtemp(prefix="tortibol-facebook-", dir=download_root))
    max_bytes = max_download_mb * 1024 * 1024
    last_error: Exception | None = None
    warning = None

    try:
        url = resolve_facebook_url(url, cookie_text)
        context = ephemeral_cookie_file(cookie_text, download_root) if cookie_text else nullcontext()
        paths: tuple[Path, ...] = ()
        with context as cookiefile:
            ytdlp = ("yt-dlp", lambda: _download_with_ytdlp(url, work_dir, max_bytes, cookiefile))
            gallery = ("gallery-dl", lambda: _download_with_gallery_dl(url, work_dir, max_download_mb, cookiefile))
            page = ("page", lambda: _download_from_page(url, work_dir, cookie_text, max_bytes))
            kind = facebook_content_type(url)
            attempts = {
                "Story": [page],
                "Photo": [gallery, page, ytdlp],
                "Post": [page, ytdlp, gallery],
            }.get(kind, [ytdlp, gallery])
            for name, attempt in attempts:
                try:
                    paths = attempt()
                except FacebookDownloadError:
                    raise
                except Exception as exc:
                    last_error = exc
                    logger.info("Facebook %s attempt failed (%s).", name, type(exc).__name__)
                if paths:
                    logger.info(
                        "Facebook download ok: method=%s type=%s items=%s cookies=%s",
                        name, kind, len(paths), bool(cookie_text),
                    )
                    break

        if not paths:
            try:
                paths = _download_post_image(url, work_dir, cookie_text, max_bytes)
            except requests.RequestException as exc:
                last_error = exc
            if paths:
                warning = "Postning faqat asosiy rasmi olindi."

        if not paths:
            if last_error is not None:
                raise _translate_error(last_error) from last_error
            raise FacebookAccessError("Facebook mediasini olib bo'lmadi.")

        sizes = [path.stat().st_size for path in paths]
        if any(size > max_bytes for size in sizes) or sum(sizes) > max_bytes:
            raise FacebookDownloadError("Facebook media hajmi belgilangan limitdan katta.")

        return FacebookDownloadedMedia(paths=paths, work_dir=work_dir, warning=warning)
    except FacebookDownloadError:
        shutil.rmtree(work_dir, ignore_errors=True)
        raise
    except Exception as exc:
        shutil.rmtree(work_dir, ignore_errors=True)
        raise _translate_error(exc) from exc
