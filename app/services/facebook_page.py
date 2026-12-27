"""Facebook sahifasidagi JSON'dan story va post medialarini ajratadi.

yt-dlp/gallery-dl story va ko'p rasmli /posts/ havolalarini qo'llamaydi.
Faqat so'ralgan story/post olinadi: tavsiyalar va izohlardagi media olinmaydi.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from urllib.parse import parse_qs, urlsplit

MAX_ITEMS = 20
SKIP_KEY_PARTS = ("comment", "feedback", "actor", "owner", "profile")
VIDEO_KEYS = (
    "browser_native_hd_url",
    "playable_url_quality_hd",
    "browser_native_sd_url",
    "playable_url",
)


@dataclass(frozen=True, slots=True)
class PageMedia:
    url: str
    kind: str  # "photo" yoki "video"


def page_json(page: str) -> list:
    blobs = []
    for body in re.findall(r'<script type="application/json"[^>]*>(.*?)</script>', page, re.S):
        try:
            blobs.append(json.loads(body))
        except (ValueError, RecursionError):
            continue
    return blobs


def _walk(node, *, skip: bool = False):
    """Barcha dict'larni hujjatdagi tartibda qaytaradi."""
    stack = [node]
    while stack:
        item = stack.pop()
        if isinstance(item, dict):
            yield item
            stack.extend(
                value
                for key, value in reversed(item.items())
                if not (skip and any(part in key.lower() for part in SKIP_KEY_PARTS))
            )
        elif isinstance(item, list):
            stack.extend(reversed(item))


def _video_url(media: dict) -> str | None:
    found: dict[str, str] = {}
    progressive: list[tuple[bool, str]] = []
    for node in _walk(media, skip=True):
        for key in VIDEO_KEYS:
            if isinstance(node.get(key), str) and node[key]:
                found.setdefault(key, node[key])
        if isinstance(node.get("progressive_url"), str):
            quality = str((node.get("metadata") or {}).get("quality", ""))
            progressive.append((quality.upper() == "HD", node["progressive_url"]))
    for key in VIDEO_KEYS[:2]:
        if key in found:
            return found[key]
    if progressive:
        return max(progressive, key=lambda item: item[0])[1]
    return next((found[key] for key in VIDEO_KEYS[2:] if key in found), None)


def _media_from(root) -> list[PageMedia]:
    order: list[str] = []
    best: dict[str, tuple[int, PageMedia]] = {}
    for node in _walk(root, skip=True):
        kind = node.get("__typename")
        if kind == "Video":
            url = _video_url(node)
            candidate = (1, PageMedia(url, "video")) if url else None
        elif kind == "Photo":
            images = [
                node[key]
                for key in ("viewer_image", "photo_image", "image")
                if isinstance(node.get(key), dict) and node[key].get("uri")
            ]
            if not images:
                continue
            image = max(images, key=lambda item: item.get("width") or 0)
            candidate = (image.get("width") or 0, PageMedia(image["uri"], "photo"))
        else:
            continue
        if candidate is None:
            continue
        key = str(node.get("id") or candidate[1].url)
        if key not in best:
            order.append(key)
        if key not in best or candidate[0] > best[key][0]:
            best[key] = candidate
    return [best[key][1] for key in order][:MAX_ITEMS]


def _story_media(url: str, blobs: list) -> list[PageMedia]:
    parts = [p for p in urlsplit(url).path.split("/") if p]
    card_id = parts[2] if len(parts) > 2 else None
    nodes = [
        edge.get("node")
        for blob in blobs
        for item in _walk(blob)
        if isinstance(item.get("unified_stories"), dict)
        for edge in item["unified_stories"].get("edges") or []
        if isinstance(edge, dict) and isinstance(edge.get("node"), dict)
    ]
    if card_id:
        wanted = card_id.rstrip("=")
        nodes = [n for n in nodes if str(n.get("id", "")).rstrip("=") == wanted]
    return _media_from([n.get("attachments") for n in nodes])


def _post_id(url: str) -> str | None:
    parsed = urlsplit(url)
    query = parse_qs(parsed.query)
    if query.get("story_fbid"):
        return query["story_fbid"][0]
    match = re.search(r"/(?:posts|permalink)/(?:[^/]+/)?(pfbid\w+|\d+)", parsed.path)
    return match.group(1) if match else None


def _post_media(url: str, blobs: list) -> list[PageMedia]:
    stories: dict[str, list] = {}
    for blob in blobs:
        for item in _walk(blob):
            if item.get("post_id"):
                stories.setdefault(str(item["post_id"]), []).append(item)
    wanted = _post_id(url)
    if wanted in stories:
        chosen = stories[wanted]
    elif len(stories) == 1:
        chosen = next(iter(stories.values()))
    elif wanted and wanted.startswith("pfbid") and stories:
        chosen = next(iter(stories.values()))  # birinchisi asosiy post
    else:
        return []  # boshqa postni yuborib qo'ymaslik uchun
    return _media_from([item.get("attachments") for item in chosen])


def extract_media(url: str, page: str) -> list[PageMedia]:
    blobs = page_json(page)
    if "/stories/" in urlsplit(url).path:
        return _story_media(url, blobs)
    return _post_media(url, blobs)
