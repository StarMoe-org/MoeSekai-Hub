from __future__ import annotations

import asyncio
import os
import re
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
from PIL import Image

from src.common.http import RetryConfig, create_async_client, get_bytes, get_json
from src.common.io import atomic_write_bytes, read_json, write_json

MANGA_API_TEMPLATE = (
    "https://api.bilibili.com/x/polymer/web-dynamic/v1/feed/space/search"
    "?host_mid=13148307&page={page}&offset={page}&keyword=%E6%BC%AB%E7%94%BB"
    "&features=itemOpusStyle,opusBigCover,forwardListHidden"
)

MANGA_TAGS = {"#SEKAI四格漫画#", "#SEKAI四格漫畫#"}
# "第391话「千姿百态」", "第285话联动特别篇「魔法与科学」", "第43话「#生日 #跟朋友一起 」". A number without a quoted
# title is a notice about a strip ("第145话将推迟至明天发布"), not the strip.
TITLE_PATTERN = re.compile(r"第\s*(?P<number>\d+)\s*话[^「『\"\n#]{0,8}[「『\"](?P<title>[^」』\"\n]+)[」』\"]")
CONTRIBUTOR_PATTERN = re.compile(r"(?P<role>[^\s：:#]{1,12})\s*[：:]\s*(?P<name>[^：:\n#]+)")
DOWNLOAD_CONCURRENCY = 16
PAGE_UPPER_BOUND = 500
NO_PROGRESS_PAGE_LIMIT = 8

# The first five strips were posted as "第一话"…, most of them without the tag.
POST_OVERRIDES: dict[str, dict[str, Any]] = {
    "440789139224781876": {
        "id": 1,
        "title": "姐姐诞生？",
        # the post itself has the strip cut in two; this is the whole one from the group's year-end collection
        "manga": "https://i0.hdslb.com/bfs/article/975e4fffaddb2e03745a5122ea4169de8611e86c.jpg",
    },
    "441496657778216734": {"id": 2, "title": "偶像练习 谈话篇"},
    "441786993269411460": {"id": 3, "title": "我们能做到的事"},
    "442135804741796083": {"id": 4, "title": "无法地带"},
    "442514715352266125": {"id": 5, "title": "感受孤独"},
}

# Tagged strips with a numbering of their own; they live in mangas/specials.json.
NOT_NUMBERED_POSTS = frozenset(
    {
        # the 2019 pre-launch strips drawn by KEI, 1-6
        "564669748528878649",
        "565720666896303123",
        "567624686023532235",
        "575091456602869281",
        "575800568589445653",
        "575902952019572251",
        # the Ora2 collaboration, 1-4
        "822306286668349570",
        "823032819027542019",
        "841396999692484608",
        "841404726337601844",
    }
)

MANGA_IMAGE_FORMAT = "webp"
WEBP_QUALITY = 90
WEBP_METHOD = 6


def encode_image_as_webp(image_bytes: bytes) -> bytes:
    """Decode raw image bytes and re-encode as WebP.

    Raises on any decode/encode error so callers can treat it as a failed download.
    """
    with Image.open(BytesIO(image_bytes)) as image:
        rgb = image.convert("RGB")
        buffer = BytesIO()
        rgb.save(buffer, format="WEBP", quality=WEBP_QUALITY, method=WEBP_METHOD)
        return buffer.getvalue()


def _is_manga_post(content: str) -> bool:
    return any(tag in content for tag in MANGA_TAGS)


def parse_title_and_number(content: str) -> tuple[int, str] | None:
    match = TITLE_PATTERN.search(content)
    if match is None:
        return None
    number = int(match.group("number"))
    title = match.group("title").strip().strip("「」『』\"'[]")
    if not title:
        return None
    return number, title


def parse_contributors(content: str) -> dict[str, str]:
    contributors: dict[str, str] = {}
    for match in CONTRIBUTOR_PATTERN.finditer(content):
        role = match.group("role").strip()
        name = match.group("name").strip()
        if not role or not name:
            continue
        if role.startswith("第") or "话" in role:
            continue
        contributors[role] = name
    return contributors


def _post_id(item: dict[str, Any], jump_url: str) -> str:
    return str(item.get("id_str") or "") or jump_url.rstrip("/").rsplit("/", 1)[-1]


def normalize_bilibili_url(url: str) -> str:
    if not url:
        return url
    if url.startswith("//"):
        return "https:" + url
    return url


def parse_manga_item(item: dict[str, Any]) -> dict[str, Any] | None:
    try:
        opus = item["modules"]["module_dynamic"]["major"]["opus"]
        content = opus["summary"]["text"]
        jump_url = normalize_bilibili_url(str(opus.get("jump_url", "")))
        post_id = _post_id(item, jump_url)
        override = POST_OVERRIDES.get(post_id)
        if not isinstance(content, str) or post_id in NOT_NUMBERED_POSTS:
            return None
        if override is None and not _is_manga_post(content):
            return None

        parsed = (int(override["id"]), str(override["title"])) if override else parse_title_and_number(content)
        if parsed is None:
            return None
        number, title = parsed

        pictures = opus.get("pics") or []
        if not pictures or not isinstance(pictures[0], dict):
            return None
        image_url = normalize_bilibili_url(str((override or {}).get("manga") or pictures[0].get("url", "")))
        if not image_url:
            return None

        publish_ts = int(item["modules"]["module_author"]["pub_ts"])
    except (KeyError, IndexError, TypeError, ValueError):
        return None

    return {
        "id": number,
        "title": title,
        "manga": image_url,
        "date": publish_ts,
        "url": jump_url,
        "contributors": parse_contributors(content),
    }


async def fetch_manga_metadata(cookie: str = "") -> dict[str, dict[str, Any]]:
    headers: dict[str, str] = {}
    if cookie:
        headers["cookie"] = cookie

    mangas: dict[str, dict[str, Any]] = {}
    max_seen_number = 0
    no_progress_pages = 0

    async with create_async_client(headers=headers) as client:
        for page in range(1, PAGE_UPPER_BOUND + 1):
            api_url = MANGA_API_TEMPLATE.format(page=page)
            payload = await get_json(client, api_url, retry_config=RetryConfig(attempts=6))
            items = payload.get("data", {}).get("items", [])
            if not items:
                break

            new_count = 0
            for item in items:
                if not isinstance(item, dict):
                    continue
                manga = parse_manga_item(item)
                if manga is None:
                    continue
                manga_id = manga["id"]
                max_seen_number = max(max_seen_number, manga_id)
                new_count += 1
                rival = mangas.get(str(manga_id))
                if rival is None or manga["date"] > rival["date"]:
                    mangas[str(manga_id)] = manga

            if max_seen_number > 0 and len(mangas) >= max_seen_number:
                break

            if new_count == 0:
                no_progress_pages += 1
            else:
                no_progress_pages = 0
            if no_progress_pages >= NO_PROGRESS_PAGE_LIMIT:
                break

    return dict(sorted(mangas.items(), key=lambda item: item[1]["id"], reverse=True))


def _should_redownload_image(
    manga_id: int,
    target_path: Path,
    metadata: dict[str, dict[str, Any]],
    previous_metadata: dict[str, Any],
) -> bool:
    if not target_path.exists():
        return True
    previous_item = previous_metadata.get(str(manga_id))
    if not isinstance(previous_item, dict):
        return False
    previous_url = previous_item.get("manga")
    current_url = metadata[str(manga_id)].get("manga")
    return isinstance(previous_url, str) and isinstance(current_url, str) and previous_url != current_url


@dataclass(frozen=True)
class DownloadCandidate:
    manga_id: int
    image_url: str
    target_path: Path
    changed_url: bool


async def _download_image(
    client: httpx.AsyncClient,
    semaphore: asyncio.Semaphore,
    manga_id: int,
    image_url: str,
    target_path: Path,
) -> bool:
    async with semaphore:
        image_bytes = await get_bytes(client, image_url, retry_config=RetryConfig(attempts=6))
        webp_bytes = encode_image_as_webp(image_bytes)
        atomic_write_bytes(target_path, webp_bytes)
        return True


async def download_manga_images(
    metadata: dict[str, dict[str, Any]],
    previous_metadata: dict[str, Any],
    output_dir: Path,
) -> tuple[dict[str, int], set[int]]:
    output_dir.mkdir(parents=True, exist_ok=True)
    semaphore = asyncio.Semaphore(DOWNLOAD_CONCURRENCY)
    to_download: list[DownloadCandidate] = []

    for key, item in metadata.items():
        manga_id = int(key)
        image_url = str(item.get("manga", ""))
        if not image_url:
            continue
        parsed_url = urlparse(image_url)
        if not parsed_url.scheme:
            continue

        target_path = output_dir / f"{manga_id}.{MANGA_IMAGE_FORMAT}"
        changed_url = False
        previous_item = previous_metadata.get(str(manga_id))
        if isinstance(previous_item, dict):
            previous_url = previous_item.get("manga")
            current_url = metadata[str(manga_id)].get("manga")
            changed_url = isinstance(previous_url, str) and isinstance(current_url, str) and previous_url != current_url
        if _should_redownload_image(manga_id, target_path, metadata, previous_metadata):
            to_download.append(
                DownloadCandidate(
                    manga_id=manga_id,
                    image_url=image_url,
                    target_path=target_path,
                    changed_url=changed_url,
                )
            )

    success_count = 0
    failure_count = 0
    failed_changed_url_ids: set[int] = set()

    async with create_async_client() as client:
        tasks = [_download_image(client, semaphore, item.manga_id, item.image_url, item.target_path) for item in to_download]
        results = await asyncio.gather(*tasks, return_exceptions=True)

    for candidate, result in zip(to_download, results, strict=True):
        if isinstance(result, Exception):
            failure_count += 1
            if candidate.changed_url:
                failed_changed_url_ids.add(candidate.manga_id)
        elif result:
            success_count += 1

    return (
        {
            "download_required": len(to_download),
            "download_success": success_count,
            "download_failed": failure_count,
        },
        failed_changed_url_ids,
    )


def merge_with_previous(
    metadata: dict[str, dict[str, Any]],
    previous_metadata: dict[str, Any],
) -> dict[str, dict[str, Any]]:
    """Keep strips the feed search leaves out this time; it does not return every post on every run."""
    known = {key: item for key, item in previous_metadata.items() if isinstance(item, dict)}
    return dict(sorted({**known, **metadata}.items(), key=lambda item: int(item[0]), reverse=True))


def build_metadata_to_persist(
    metadata: dict[str, dict[str, Any]],
    previous_metadata: dict[str, Any],
    failed_changed_url_ids: set[int],
) -> dict[str, dict[str, Any]]:
    """Carry `rev` along and raise it when a picture was replaced: the CDN keeps a picture's address for a year."""
    output: dict[str, dict[str, Any]] = {}
    for key, item in metadata.items():
        merged_item = dict(item)
        output[key] = merged_item

        previous_item = previous_metadata.get(key)
        if not isinstance(previous_item, dict):
            continue
        rev = int(previous_item.get("rev", 0))
        previous_url = previous_item.get("manga")
        if isinstance(previous_url, str) and previous_url and previous_url != item.get("manga"):
            if int(key) in failed_changed_url_ids:
                # Keep old image URL when changed-url download failed; this guarantees retry next run.
                merged_item["manga"] = previous_url
            else:
                rev += 1
        if rev:
            merged_item["rev"] = rev
    return output


async def update_manga(
    metadata_path: Path = Path("mangas/mangas.json"),
    output_dir: Path = Path("mangas"),
    cookie: str | None = None,
) -> dict[str, int]:
    resolved_cookie = cookie if cookie is not None else os.getenv("BILIBILI_COOKIE", "")
    previous_metadata_raw = read_json(metadata_path, default={})
    previous_metadata = previous_metadata_raw if isinstance(previous_metadata_raw, dict) else {}

    metadata = merge_with_previous(await fetch_manga_metadata(cookie=resolved_cookie), previous_metadata)
    download_stats, failed_changed_url_ids = await download_manga_images(metadata, previous_metadata, output_dir)
    metadata_to_persist = build_metadata_to_persist(metadata, previous_metadata, failed_changed_url_ids)
    for key, item in metadata_to_persist.items():
        item.pop("missing", None)
        # The post can outlive its picture; readers then have the original to fall back on.
        if not (output_dir / f"{key}.{MANGA_IMAGE_FORMAT}").exists():
            item["missing"] = True
    write_json(metadata_path, metadata_to_persist)
    return {
        "metadata_total": len(metadata_to_persist),
        **download_stats,
    }
