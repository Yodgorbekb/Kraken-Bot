from __future__ import annotations

import asyncio
import ipaddress
import logging
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

import aiohttp

from app.services.instagram import InstagramDownloadError, InstagramDownloadedMedia

logger = logging.getLogger(__name__)

MEDIA_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".mp4", ".mov", ".webm", ".m4v"}


class CobaltError(InstagramDownloadError):
    pass


def _validate_instance_url(value: str) -> str:
    parsed = urlsplit(value.strip())
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise CobaltError("Cobalt URL http:// yoki https:// bilan boshlanishi kerak.")
    if parsed.username or parsed.password:
        raise CobaltError("Cobalt URL ichiga login/parol qo'ymang.")
    if parsed.query or parsed.fragment:
        raise CobaltError("Cobalt URL query yoki fragment parametrlarisiz bo'lishi kerak.")
    return value.rstrip("/")


def _safe_download_url(value: str, instance_host: str) -> bool:
    parsed = urlsplit(value)
    if parsed.scheme not in {"https", "http"} or not parsed.hostname:
        return False
    if parsed.username or parsed.password:
        return False
    host = parsed.hostname.casefold()
    if host == instance_host.casefold():
        return True
    if parsed.scheme != "https":
        return False
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return True
    return address.is_global


async def test_cobalt_instance(base_url: str, api_key: str = "") -> str:
    base_url = _validate_instance_url(base_url)
    headers = {"Accept": "application/json"}
    if api_key:
        headers["Authorization"] = f"Api-Key {api_key}"
    timeout = aiohttp.ClientTimeout(total=12)
    try:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(base_url + "/", headers=headers) as response:
                if response.status >= 400:
                    raise CobaltError(f"Cobalt health-check HTTP {response.status}.")
                content = await response.text()
                return content[:180].replace("\n", " ")
    except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
        raise CobaltError("Cobalt serveriga ulanib bo'lmadi. URL va portni tekshiring.") from exc


async def download_with_cobalt(
    url: str,
    base_url: str,
    download_root: Path,
    max_download_mb: int,
    api_key: str = "",
) -> InstagramDownloadedMedia:
    """Download public media from an administrator-owned Cobalt instance."""
    if not base_url.strip():
        raise CobaltError("Cobalt URL sozlanmagan.")
    base_url = _validate_instance_url(base_url)
    instance_host = urlsplit(base_url).hostname or ""
    max_bytes = max_download_mb * 1024 * 1024

    headers = {
        "Accept": "application/json",
        "Content-Type": "application/json",
    }
    if api_key:
        headers["Authorization"] = f"Api-Key {api_key}"

    request_body = {
        "url": url,
        "videoQuality": "1080",
        "filenameStyle": "pretty",
        "youtubeVideoCodec": "h264",
        "youtubeVideoContainer": "mp4",
    }
    timeout = aiohttp.ClientTimeout(total=45, connect=10)
    try:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.post(base_url + "/", json=request_body, headers=headers) as response:
                try:
                    payload = await response.json(content_type=None)
                except Exception as exc:
                    raise CobaltError("Cobalt JSON formatida javob qaytarmadi.") from exc
                if response.status >= 400:
                    code = str(payload.get("error") or payload.get("code") or response.status)
                    raise CobaltError(f"Cobalt so'rovni rad etdi: {code[:140]}.")

            status = str(payload.get("status") or "")
            if status == "error":
                error = payload.get("error") or {}
                code = error.get("code") if isinstance(error, dict) else str(error)
                raise CobaltError(f"Cobalt media'ni olmadi: {str(code or 'unknown')[:140]}.")
            if status == "picker":
                entries = payload.get("picker") or []
                urls = [
                    (str(item.get("url") or ""), str(item.get("type") or "video"))
                    for item in entries
                    if isinstance(item, dict) and item.get("url")
                ]
            elif status in {"tunnel", "redirect"}:
                media_url = str(payload.get("url") or "")
                urls = [(media_url, "video")]
            else:
                raise CobaltError(
                    f"Cobalt qo'llab-quvvatlanmagan javob qaytardi: {status or 'unknown'}."
                )

            if not urls:
                raise CobaltError("Cobalt media havolasini qaytarmadi.")
            if len(urls) > 20:
                urls = urls[:20]

            work_dir = Path(tempfile.mkdtemp(prefix="tortibol-cobalt-", dir=download_root))
            paths: list[Path] = []
            total = 0
            try:
                for index, (media_url, media_type) in enumerate(urls, start=1):
                    if not _safe_download_url(media_url, instance_host):
                        raise CobaltError("Cobalt xavfsiz bo'lmagan media URL qaytardi.")
                    parsed = urlsplit(media_url)
                    suffix = Path(parsed.path).suffix.lower()
                    if suffix not in MEDIA_SUFFIXES:
                        suffix = ".jpg" if media_type.casefold() in {"photo", "image"} else ".mp4"
                    target = work_dir / f"{index:03d}{suffix}"
                    size = 0
                    current_url = media_url
                    media_response = None
                    for _redirect_hop in range(6):
                        if not _safe_download_url(current_url, instance_host):
                            raise CobaltError("Cobalt xavfsiz bo'lmagan redirect URL qaytardi.")
                        media_response = await session.get(current_url, allow_redirects=False)
                        if media_response.status in {301, 302, 303, 307, 308}:
                            location = media_response.headers.get("Location") or ""
                            await media_response.release()
                            if not location:
                                raise CobaltError("Cobalt redirect manzili bo'sh.")
                            from urllib.parse import urljoin
                            current_url = urljoin(current_url, location)
                            continue
                        break
                    if media_response is None:
                        raise CobaltError("Cobalt redirect tsikli oshib ketdi.")
                    async with media_response:
                        if media_response.status >= 400:
                            raise CobaltError(f"Cobalt media faylni bermadi (HTTP {media_response.status}).")
                        raw_cl = (media_response.headers.get("Content-Length") or "0").strip()
                        try:
                            content_length = max(0, int(raw_cl))
                        except ValueError:
                            content_length = 0
                        if content_length and total + content_length > max_bytes:
                            raise CobaltError("Cobalt media hajmi belgilangan limitdan katta.")
                            with target.open("wb") as output:
                                async for chunk in media_response.content.iter_chunked(256 * 1024):
                                    size += len(chunk)
                                    if total + size > max_bytes:
                                        raise CobaltError("Cobalt media hajmi belgilangan limitdan katta.")
                                    output.write(chunk)
                    if size <= 0:
                        target.unlink(missing_ok=True)
                        continue
                    total += size
                    paths.append(target)

                if not paths:
                    raise CobaltError("Cobalt bo'sh media qaytardi.")
                return InstagramDownloadedMedia(paths=tuple(paths), work_dir=work_dir)
            except Exception:
                import shutil
                shutil.rmtree(work_dir, ignore_errors=True)
                raise
    except CobaltError:
        raise
    except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
        raise CobaltError("Cobalt media yuklashida tarmoq xatosi yuz berdi.") from exc
