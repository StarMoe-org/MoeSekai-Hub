"""Japanese originals of the official 4-koma, from the posts of the game's own account.

``mangas/originals.json`` lists them by the official number and ``mangas/jp/{number}.webp`` holds the pictures.
A run reads the account's media timeline back to the newest post already listed, so it costs a few requests a day.
"""

from __future__ import annotations

import asyncio
import re
from io import BytesIO
from pathlib import Path
from typing import Any

from PIL import Image

from src.common.http import RetryConfig, create_async_client, get_bytes, get_json
from src.common.io import atomic_write_bytes, read_json, write_json
from src.tasks.manga import WEBP_METHOD

TIMELINE_URL = "https://api.fxtwitter.com/2/profile/pj_sekai/media"
POST_URL_TEMPLATE = "https://x.com/pj_sekai/status/{post}"

# "第393話「…」"; now and then the account leaves the 第 out.
EPISODE_PATTERN = re.compile(r"(?:第\s*)?(?P<number>\d+)\s*話\s*[「『](?P<title>[^」』\n]+)[」』]")
# "4コママンガ第173話の…修正した画像を再度投稿…", "第174話「…」に関して、…再度4コマを投稿…"
CORRECTION_PATTERN = re.compile(r"第\s*(?P<number>\d+)\s*話")
CORRECTION_WORDS = ("再度", "修正", "訂正")
STRIP_WORD = "4コマ"
# The Memories events show old strips again next to the story they came out with.
RECAP_WORD = "総集編"

MAX_PAGES = 60
PAGE_PAUSE_SECONDS = 0.5
MAX_NUMBER_GAP = 20
MIN_STRIP_RATIO = 2.5
WEBP_QUALITY = 85


def encode_original(image_bytes: bytes) -> bytes:
    with Image.open(BytesIO(image_bytes)) as image:
        buffer = BytesIO()
        image.convert("RGB").save(buffer, format="WEBP", quality=WEBP_QUALITY, method=WEBP_METHOD)
        return buffer.getvalue()


def original_image_url(url: str) -> str:
    base, _, extension = url.split("?", 1)[0].rpartition(".")
    return f"{base}?format={extension}&name=orig"


def parse_original(post: dict[str, Any]) -> dict[str, Any] | None:
    """Read one post; None unless it carries a strip. ``title`` is None for a correction that gives only the number."""
    text = str(post.get("text") or "")
    if STRIP_WORD not in text or RECAP_WORD in text:
        return None

    photos = (post.get("media") or {}).get("photos") or []
    if not photos:
        return None
    photo = photos[0]
    width, height = int(photo.get("width") or 0), int(photo.get("height") or 0)
    if width <= 0 or height / width < MIN_STRIP_RATIO:
        return None

    correction = any(word in text for word in CORRECTION_WORDS)
    match = EPISODE_PATTERN.search(text) or (CORRECTION_PATTERN.search(text) if correction else None)
    if match is None:
        return None
    return {
        "id": int(match["number"]),
        "title": match["title"].strip() if "title" in match.re.groupindex else None,
        "date": int(post["created_timestamp"]),
        "post": str(post["id"]),
        "image": original_image_url(str(photo["url"])),
        "correction": correction,
    }


def apply_original(originals: dict[str, dict[str, Any]], found: dict[str, Any]) -> dict[str, Any] | None:
    """The entry to store for a found strip, or None when its number cannot be right."""
    entry = {
        "id": found["id"],
        "title": found["title"],
        "date": found["date"],
        "url": POST_URL_TEMPLATE.format(post=found["post"]),
        "image": found["image"],
    }
    known = originals.get(str(found["id"]))
    if known is None:
        newest = max((int(key) for key in originals), default=0)
        if found["title"] is None or not newest < found["id"] <= newest + MAX_NUMBER_GAP:
            return None
        return entry
    if not found["correction"] and found["title"] != known["title"]:
        return None
    # The same strip posted again: a sharper or corrected picture. Its first day stays its date.
    return {**entry, "title": found["title"] or known["title"], "date": known["date"] or found["date"], "rev": int(known.get("rev", 0)) + 1}


def _post_number(url: str | None) -> int:
    tail = (url or "").rsplit("/", 1)[-1]
    return int(tail) if tail.isdigit() else 0


async def fetch_new_posts(client: Any, newest_known: int) -> list[dict[str, Any]]:
    """Posts newer than ``newest_known``, oldest first."""
    posts: dict[int, dict[str, Any]] = {}
    cursor: str | None = None
    for _ in range(MAX_PAGES):
        payload = await get_json(
            client,
            TIMELINE_URL,
            params={"cursor": cursor} if cursor else None,
            retry_config=RetryConfig(attempts=6),
        )
        results = payload.get("results") or []
        if not results:
            if cursor is None:
                raise RuntimeError("the official account's timeline came back empty")
            break
        posts.update({int(post["id"]): post for post in results if int(post["id"]) > newest_known})
        if int(results[-1]["id"]) <= newest_known:
            break
        next_cursor = (payload.get("cursor") or {}).get("bottom")
        if not next_cursor or next_cursor == cursor:
            break
        cursor = next_cursor
        await asyncio.sleep(PAGE_PAUSE_SECONDS)
    else:
        print(f"[update-manga-originals] stopped after {MAX_PAGES} pages without reaching post {newest_known}")
    return [posts[number] for number in sorted(posts)]


async def update_manga_originals(
    metadata_path: Path = Path("mangas/originals.json"),
    output_dir: Path = Path("mangas/jp"),
) -> dict[str, int]:
    originals: dict[str, dict[str, Any]] = read_json(metadata_path, default={})
    if not originals:
        raise RuntimeError(f"{metadata_path} is missing: this task only adds to the list")
    newest_known = max(_post_number(item.get("url")) for item in originals.values())

    added = replaced = skipped = 0
    try:
        async with create_async_client() as client:
            for post in await fetch_new_posts(client, newest_known):
                found = parse_original(post)
                if found is None:
                    continue
                entry = apply_original(originals, found)
                if entry is None:
                    skipped += 1
                    print(f"[update-manga-originals] skipped {found['post']}: 第{found['id']}話「{found['title']}」 does not fit the list")
                    continue
                key = str(entry["id"])
                # A failed download ends the run here, so the next one starts again from this post.
                image_bytes = await get_bytes(client, entry["image"], retry_config=RetryConfig(attempts=6))
                atomic_write_bytes(output_dir / f"{key}.webp", encode_original(image_bytes))
                replaced += key in originals
                added += key not in originals
                originals[key] = entry
    finally:
        if added or replaced:
            write_json(metadata_path, dict(sorted(originals.items(), key=lambda item: int(item[0]), reverse=True)))
    return {"originals_total": len(originals), "added": added, "replaced": replaced, "skipped": skipped}
