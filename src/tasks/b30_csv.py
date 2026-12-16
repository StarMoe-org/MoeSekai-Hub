from __future__ import annotations

import csv
import io
import sys
import unicodedata
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from src.common.http import RetryConfig, create_async_client, get_json, get_text
from src.common.io import atomic_write_text

JP_B30_CSV_URL = (
    "https://docs.google.com/spreadsheets/d/1B8tX9VL2PcSJKyuHFVd2UT_8kYlY4ZdwHwg9MfWOPug/"
    "export?format=csv&gid=1855810409"
)
CN_B30_CSV_URL = (
    "https://docs.google.com/spreadsheets/d/1Yv3GXnCIgEIbHL72EuZ-d5q_l-auPgddWi4Efa14jq0/"
    "export?format=csv&gid=182216"
)
JP_MUSICS_URL = "https://metadata.exmeaning.com/jp/master/musics.json"
JP_MUSIC_DIFFICULTIES_URL = "https://metadata.exmeaning.com/jp/master/musicDifficulties.json"
EXPECTED_HEADERS = ["Song", "", "Constant", "Level", "Note Count", "Difficulty", "Song ID", "Notes"]
MIN_JP_ROWS = 100
MIN_CN_ROWS = 5
JP_NAME_FIELD = ""
SONG_ID_FIELD = "Song ID"


@dataclass(frozen=True)
class JpMusicIndex:
    """JP master data used to check the sheets' Song ID column."""

    titles: dict[int, str]
    # (music id, difficulty in lower case) -> total note count
    note_counts: dict[tuple[int, str], int]


@dataclass(frozen=True)
class SongIdFix:
    row: int  # 1-based data row in merged_chart.csv (the header is row 0)
    name: str
    difficulty: str
    old_id: int
    new_id: int


def _normalize_title(text: str) -> str:
    return "".join(unicodedata.normalize("NFKC", text).split()).casefold()


def build_jp_music_index(
    musics: Iterable[Mapping[str, Any]],
    difficulties: Iterable[Mapping[str, Any]] = (),
) -> JpMusicIndex:
    titles = {int(music["id"]): str(music["title"]) for music in musics if music.get("title")}
    note_counts = {
        (int(entry["musicId"]), str(entry["musicDifficulty"]).lower()): int(entry["totalNoteCount"])
        for entry in difficulties
        if entry.get("totalNoteCount") is not None
    }
    return JpMusicIndex(titles=titles, note_counts=note_counts)


def _parse_int(text: str) -> int | None:
    try:
        return int(text.strip())
    except ValueError:
        return None


def fix_song_ids(rows: list[dict[str, str]], index: JpMusicIndex) -> list[SongIdFix]:
    """Correct Song IDs that the sheets assign to the wrong song, in place.

    A row is rewritten only when its JP name matches exactly one JP song, its
    current Song ID is a JP song with a different title, and its note count
    does not match the current ID's chart (a match there means the name is the
    part that is wrong). Rows with blank or misspelled names and rows for songs
    that are not on JP (CN/KR originals) are left alone.
    """
    ids_by_name: dict[str, list[int]] = {}
    for music_id, title in index.titles.items():
        ids_by_name.setdefault(_normalize_title(title), []).append(music_id)

    fixes: list[SongIdFix] = []
    for row_number, row in enumerate(rows, start=1):
        name = row.get(JP_NAME_FIELD, "").strip()
        current_id = _parse_int(row.get(SONG_ID_FIELD, ""))
        if not name or current_id is None or current_id not in index.titles:
            continue
        key = _normalize_title(name)
        if not key or _normalize_title(index.titles[current_id]) == key:
            continue
        candidates = ids_by_name.get(key, [])
        if len(candidates) != 1:
            continue
        difficulty = row.get("Difficulty", "").strip().lower()
        note_count = _parse_int(row.get("Note Count", ""))
        if note_count is not None and index.note_counts.get((current_id, difficulty)) == note_count:
            continue
        new_id = candidates[0]
        row[SONG_ID_FIELD] = str(new_id)
        fixes.append(SongIdFix(row_number, name, difficulty, current_id, new_id))
    return fixes


def _strip_ignorable_trailing_columns(fieldnames: list[str], rows: list[list[str]]) -> tuple[list[str], list[list[str]]]:
    expected_len = len(EXPECTED_HEADERS)
    if len(fieldnames) <= expected_len:
        return fieldnames, rows

    extra_fieldnames = fieldnames[expected_len:]
    if fieldnames[:expected_len] != EXPECTED_HEADERS or any(fieldname.strip() for fieldname in extra_fieldnames):
        return fieldnames, rows

    return fieldnames[:expected_len], [row[:expected_len] for row in rows]


def parse_csv_rows(csv_text: str) -> tuple[list[str], list[dict[str, str]]]:
    reader = csv.reader(io.StringIO(csv_text.lstrip("\ufeff")))
    try:
        fieldnames = [f.strip() for f in next(reader)]
    except StopIteration as exc:
        raise ValueError("CSV has no header row") from exc

    raw_rows = list(reader)
    fieldnames, raw_rows = _strip_ignorable_trailing_columns(fieldnames, raw_rows)
    rows = [
        {fieldname: (row[index] if index < len(row) else "") for index, fieldname in enumerate(fieldnames)}
        for row in raw_rows
    ]
    return fieldnames, rows


def _build_csv_text(fieldnames: list[str], rows: list[dict[str, str]]) -> str:
    buffer = io.StringIO(newline="")
    writer = csv.DictWriter(buffer, fieldnames=fieldnames, lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return buffer.getvalue()


def _validate_headers(source: str, fieldnames: list[str]) -> None:
    if fieldnames != EXPECTED_HEADERS:
        raise ValueError(f"{source} CSV header mismatch: expected {EXPECTED_HEADERS}, got {fieldnames}")


def _validate_row_count(source: str, rows: list[dict[str, str]], min_rows: int) -> None:
    if len(rows) < min_rows:
        raise ValueError(f"{source} CSV row count too small: expected >= {min_rows}, got {len(rows)}")


def merge_b30_csv_texts(
    jp_text: str,
    cn_text: str,
    jp_music_index: JpMusicIndex | None = None,
    fixes_out: list[SongIdFix] | None = None,
) -> tuple[str, int, int]:
    """Merge the JP and CN sheets; with a JP music index, also fix wrong Song IDs.

    Fixes are appended to ``fixes_out`` when given.
    """
    jp_fields, jp_rows = parse_csv_rows(jp_text)
    cn_fields, cn_rows = parse_csv_rows(cn_text)
    _validate_headers("JP", jp_fields)
    _validate_headers("CN", cn_fields)
    _validate_row_count("JP", jp_rows, MIN_JP_ROWS)
    _validate_row_count("CN", cn_rows, MIN_CN_ROWS)

    merged_rows = jp_rows + cn_rows
    if jp_music_index is not None:
        fixes = fix_song_ids(merged_rows, jp_music_index)
        if fixes_out is not None:
            fixes_out.extend(fixes)
    merged_text = _build_csv_text(jp_fields, merged_rows)
    return merged_text, len(jp_rows), len(cn_rows)


async def _fetch_jp_music_index(client: Any) -> JpMusicIndex | None:
    try:
        musics = await get_json(client, JP_MUSICS_URL, retry_config=RetryConfig(attempts=4))
        difficulties = await get_json(
            client, JP_MUSIC_DIFFICULTIES_URL, retry_config=RetryConfig(attempts=4)
        )
        return build_jp_music_index(musics, difficulties)
    except Exception as exc:  # the merge must not stop when master data is unavailable
        print(
            f"[b30-csv] warning: JP master data unavailable, Song IDs left unchecked: "
            f"{type(exc).__name__}: {exc}",
            file=sys.stderr,
        )
        return None


async def update_b30_csv(
    output_dir: Path = Path("data/pjskb30"),
) -> dict[str, int]:
    output_dir.mkdir(parents=True, exist_ok=True)

    async with create_async_client() as client:
        jp_text = await get_text(client, JP_B30_CSV_URL, retry_config=RetryConfig(attempts=6))
        cn_text = await get_text(client, CN_B30_CSV_URL, retry_config=RetryConfig(attempts=6))
        jp_music_index = await _fetch_jp_music_index(client)

    fixes: list[SongIdFix] = []
    merged_text, jp_rows, cn_rows = merge_b30_csv_texts(jp_text, cn_text, jp_music_index, fixes)
    for fix in fixes:
        print(
            f"[b30-csv] Song ID fixed: merged_chart.csv line {fix.row + 1} {fix.name} ({fix.difficulty}) "
            f"{fix.old_id} -> {fix.new_id}"
        )

    jp_path = output_dir / "jp_chart.csv"
    cn_path = output_dir / "cn_chart.csv"
    merged_path = output_dir / "merged_chart.csv"

    atomic_write_text(jp_path, jp_text)
    atomic_write_text(cn_path, cn_text)
    atomic_write_text(merged_path, merged_text)

    return {
        "jp_rows": jp_rows,
        "cn_rows": cn_rows,
        "merged_rows": jp_rows + cn_rows,
        "song_id_fixes": len(fixes),
    }
