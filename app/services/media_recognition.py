from __future__ import annotations

import asyncio
import difflib
import logging
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

import yt_dlp
from shazamio import Shazam

logger = logging.getLogger(__name__)


class MusicRecognitionError(RuntimeError):
    pass


def extract_audio_sample(video_path: Path, seconds: int = 12) -> bytes:
    """Extract a short in-memory MP3 sample. No audio file is kept on disk."""
    if not shutil.which("ffmpeg"):
        raise MusicRecognitionError("FFmpeg topilmadi.")

    result = subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(video_path),
            "-t",
            str(seconds),
            "-vn",
            "-ac",
            "1",
            "-ar",
            "16000",
            "-b:a",
            "96k",
            "-f",
            "mp3",
            "pipe:1",
        ],
        capture_output=True,
        timeout=90,
        check=False,
    )
    if result.returncode != 0 or not result.stdout:
        detail = result.stderr.decode("utf-8", errors="ignore")[-500:]
        logger.warning("FFmpeg song-sample extraction failed: %s", detail)
        raise MusicRecognitionError("Videodan qo'shiq uchun audio namuna ajratib bo'lmadi.")
    return result.stdout


async def identify_song(audio_sample: bytes) -> dict:
    """Recognize a 12-second audio sample using ShazamIO (no API token)."""
    if not audio_sample:
        raise MusicRecognitionError("Qo'shiqni aniqlash uchun audio namuna bo'sh.")

    try:
        async with Shazam(segment_duration_seconds=12) as shazam:
            response = await shazam.recognize(audio_sample)
    except Exception as exc:
        logger.exception("Shazam recognition request failed")
        raise MusicRecognitionError(
            "Qo'shiqni aniqlash xizmati hozir javob bermadi. Keyinroq urinib ko'ring."
        ) from exc

    track = response.get("track") if isinstance(response, dict) else None
    if not isinstance(track, dict):
        raise MusicRecognitionError("Videodagi qo'shiq aniqlanmadi.")

    title = str(track.get("title") or "").strip()
    artist = str(track.get("subtitle") or "").strip()
    if not title or not artist:
        raise MusicRecognitionError("Shazam qo'shiq nomini aniq topa olmadi.")

    return {
        "title": title,
        "artist": artist,
        "track_url": str(track.get("url") or ""),
        "artwork": str(
            (track.get("images") or {}).get("coverarthq")
            or (track.get("images") or {}).get("coverart")
            or ""
        ),
    }


def _normalize(value: str) -> str:
    value = value.casefold()
    value = re.sub(r"\(.*?\)|\[.*?\]", " ", value)
    # Keep Unicode letters/digits: Shazam commonly returns Cyrillic, Arabic,
    # Turkish and other non-Latin track names.
    value = re.sub(r"[^\w]+", " ", value, flags=re.UNICODE)
    return " ".join(value.split())


def _similarity(left: str, right: str) -> float:
    left_norm = _normalize(left)
    right_norm = _normalize(right)
    if not left_norm or not right_norm:
        return 0.0
    if left_norm == right_norm:
        return 1.0
    if left_norm in right_norm or right_norm in left_norm:
        return 0.9
    return difflib.SequenceMatcher(None, left_norm, right_norm).ratio()


def _find_downloadable_soundcloud_url(title: str, artist: str) -> str | None:
    """Find a close public SoundCloud match only when its uploader enabled downloads."""
    query = f"scsearch10:{artist} - {title}"
    flat_options = {
        "quiet": True,
        "no_warnings": True,
        "ignoreconfig": True,
        "cachedir": False,
        "extract_flat": True,
        "socket_timeout": 20,
        "retries": 1,
    }

    try:
        with yt_dlp.YoutubeDL(flat_options) as ydl:
            result = ydl.extract_info(query, download=False)
    except Exception as exc:
        logger.warning("SoundCloud search failed: %s", exc)
        return None

    entries = result.get("entries") if isinstance(result, dict) else None
    if not entries:
        return None

    candidates: list[tuple[float, dict, str]] = []
    for entry in entries:
        if not isinstance(entry, dict) or entry.get("downloadable") is False:
            continue

        page_url = str(entry.get("webpage_url") or entry.get("url") or "")
        if not page_url.startswith("https://soundcloud.com/"):
            continue

        candidate_title = str(entry.get("title") or "")
        candidate_artist = str(
            entry.get("uploader")
            or entry.get("channel")
            or entry.get("artist")
            or ""
        )
        title_score = _similarity(title, candidate_title)
        artist_score = _similarity(artist, candidate_artist)
        combined_score = (title_score * 0.75) + (artist_score * 0.25)

        if title_score >= 0.76 and artist_score >= 0.48:
            candidates.append((combined_score, entry, page_url))

    candidates.sort(key=lambda item: item[0], reverse=True)

    # Flat SoundCloud search results do not always include the downloadable
    # flag. Resolve only close matches and require the full extractor to
    # confirm that the uploader enabled downloads.
    for _, entry, page_url in candidates[:5]:
        if entry.get("downloadable") is True:
            return page_url
        try:
            with yt_dlp.YoutubeDL({
                "quiet": True,
                "no_warnings": True,
                "ignoreconfig": True,
                "cachedir": False,
                "socket_timeout": 20,
                "retries": 1,
            }) as ydl:
                details = ydl.extract_info(page_url, download=False)
            if isinstance(details, dict) and details.get("downloadable") is True:
                return str(details.get("webpage_url") or page_url)
        except Exception as exc:
            logger.debug("Could not resolve SoundCloud search result: %s", exc)

    return None

def search_soundcloud_versions(
    title: str,
    artist: str,
    limit: int = 6,
) -> list[dict]:
    """Find original, mix and remix versions; mark downloads only when permitted."""
    query = f"scsearch25:{artist} {title}"
    flat_options = {
        "quiet": True,
        "no_warnings": True,
        "ignoreconfig": True,
        "cachedir": False,
        "extract_flat": True,
        "socket_timeout": 20,
        "retries": 1,
    }
    try:
        with yt_dlp.YoutubeDL(flat_options) as ydl:
            result = ydl.extract_info(query, download=False)
    except Exception as exc:
        logger.warning("SoundCloud version search failed: %s", type(exc).__name__)
        return []

    entries = result.get("entries") if isinstance(result, dict) else None
    if not entries:
        return []

    candidates: list[tuple[float, dict]] = []
    seen: set[str] = set()
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        page_url = str(entry.get("webpage_url") or entry.get("url") or "")
        if not page_url.startswith("https://soundcloud.com/") or page_url in seen:
            continue
        seen.add(page_url)
        candidate_title = str(entry.get("title") or "")
        candidate_artist = str(
            entry.get("uploader") or entry.get("channel") or entry.get("artist") or ""
        )
        title_score = _similarity(title, candidate_title)
        artist_score = _similarity(artist, candidate_artist)
        # Remixes often use the original title but a different uploader.
        if title_score < 0.58 and not _normalize(title) in _normalize(candidate_title):
            continue
        score = title_score * 0.82 + artist_score * 0.18
        candidates.append((score, entry))

    candidates.sort(key=lambda item: item[0], reverse=True)
    resolved: list[dict] = []
    detail_options = {
        "quiet": True,
        "no_warnings": True,
        "ignoreconfig": True,
        "cachedir": False,
        "socket_timeout": 20,
        "retries": 1,
        "skip_download": True,
    }
    for score, entry in candidates[: max(limit * 2, limit)]:
        page_url = str(entry.get("webpage_url") or entry.get("url") or "")
        try:
            with yt_dlp.YoutubeDL(detail_options) as ydl:
                details = ydl.extract_info(page_url, download=False)
        except Exception as exc:
            logger.debug("SoundCloud result details unavailable: %s", type(exc).__name__)
            details = entry

        if not isinstance(details, dict):
            continue
        canonical_url = str(details.get("webpage_url") or page_url)
        if not canonical_url.startswith("https://soundcloud.com/"):
            continue
        thumbnails = details.get("thumbnails") or []
        artwork = str(details.get("thumbnail") or "")
        if not artwork and thumbnails:
            best = max(
                (item for item in thumbnails if isinstance(item, dict)),
                key=lambda item: (item.get("width") or 0) * (item.get("height") or 0),
                default={},
            )
            artwork = str(best.get("url") or "")
        resolved.append({
            "title": str(details.get("title") or entry.get("title") or "SoundCloud track")[:180],
            "artist": str(details.get("uploader") or entry.get("uploader") or artist)[:100],
            "url": canonical_url,
            "artwork": artwork,
            "duration": details.get("duration") or entry.get("duration"),
            "downloadable": details.get("downloadable") is True,
            "score": round(score, 3),
        })
        if len(resolved) >= limit:
            break

    return resolved


def download_permitted_soundcloud_track(
    title: str,
    artist: str,
    download_root: Path,
    max_download_mb: int,
    page_url: str | None = None,
):
    """Download MP3 only when the SoundCloud uploader enabled downloads."""
    if not page_url:
        page_url = _find_downloadable_soundcloud_url(title, artist)
    if not page_url or not page_url.startswith("https://soundcloud.com/"):
        return None

    # Re-check permission on the exact selected URL before writing any media.
    try:
        with yt_dlp.YoutubeDL({
            "quiet": True,
            "no_warnings": True,
            "ignoreconfig": True,
            "cachedir": False,
            "socket_timeout": 20,
            "retries": 1,
            "skip_download": True,
        }) as ydl:
            details = ydl.extract_info(page_url, download=False)
        if not isinstance(details, dict) or details.get("downloadable") is not True:
            logger.info("SoundCloud uploader has not enabled downloads for selected track.")
            return None
        page_url = str(details.get("webpage_url") or page_url)
    except Exception as exc:
        logger.warning("Could not validate SoundCloud download permission: %s", type(exc).__name__)
        return None
    if not page_url:
        return None

    work_dir = Path(tempfile.mkdtemp(prefix="tortibol-song-", dir=download_root))
    max_bytes = max_download_mb * 1024 * 1024

    options = {
        "quiet": True,
        "no_warnings": True,
        "ignoreconfig": True,
        "cachedir": False,
        "format": "bestaudio/best",
        "outtmpl": str(work_dir / "%(title).100B-%(id)s.%(ext)s"),
        "max_filesize": max_bytes,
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
            ydl.download([page_url])

        audio_files = [
            path for path in work_dir.iterdir()
            if path.is_file() and path.suffix.lower() == ".mp3"
        ]
        if not audio_files:
            shutil.rmtree(work_dir, ignore_errors=True)
            return None

        path = max(audio_files, key=lambda item: item.stat().st_size)
        if path.stat().st_size > max_bytes:
            shutil.rmtree(work_dir, ignore_errors=True)
            return None

        from app.services.youtube import DownloadedMedia

        return DownloadedMedia(path=path, work_dir=work_dir)
    except Exception:
        logger.exception("SoundCloud track download failed")
        shutil.rmtree(work_dir, ignore_errors=True)
        return None
