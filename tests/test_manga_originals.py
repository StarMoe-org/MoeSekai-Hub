from __future__ import annotations

import asyncio
import json
from io import BytesIO
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from src.tasks import manga_originals
from src.tasks.manga_originals import apply_original, original_image_url, parse_original

LATEST = {
    "393": {"id": 393, "title": "うっかり連動", "date": 50, "url": "https://x.com/pj_sekai/status/1000", "image": "old"},
    "392": {"id": 392, "title": "演出家マジック", "date": 40, "url": None, "image": "old"},
}


def _post(number: int, text: str, *, size: tuple[int, int] = (1244, 4096)) -> dict[str, Any]:
    photo = {"url": f"https://pbs.twimg.com/media/P{number}.jpg?name=orig", "width": size[0], "height": size[1]}
    return {"id": str(number), "text": text, "created_timestamp": number, "media": {"photos": [photo]}}


def test_reads_a_strip_with_or_without_the_counter_prefix() -> None:
    found = parse_original(_post(1001, "4コママンガを公開✨\n\n第394話「新しい話」🎸"))
    assert found is not None
    assert (found["id"], found["title"], found["correction"]) == (394, "新しい話", False)
    assert found["image"] == "https://pbs.twimg.com/media/P1001?format=jpg&name=orig"
    assert original_image_url("https://pbs.twimg.com/media/A-b_c.png") == "https://pbs.twimg.com/media/A-b_c?format=png&name=orig"

    bare = parse_original(_post(1001, "4コママンガを公開✨ 394話「過保護者」"))
    assert bare is not None and bare["id"] == 394


@pytest.mark.parametrize(
    "post",
    [
        _post(1, "🎤総集編イベント 当時投稿された #セカイの4コマ 第25話「ドラマーの体作り」"),
        _post(1, "4コママンガ #ミクの日 特別編を公開✨ 「セカイのチャンネル」"),
        _post(1, "4コマの作者によるイラスト 第394話「横長」", size=(1920, 1080)),
        _post(1, "本日15時より「BOSS」を追加🎶"),
        {"id": "1", "text": "4コマ 第394話「画像なし」", "created_timestamp": 1, "media": {}},
    ],
)
def test_ignores_posts_that_are_not_a_new_strip(post: dict[str, Any]) -> None:
    assert parse_original(post) is None


def test_a_correction_replaces_the_picture_and_keeps_title_and_date() -> None:
    found = parse_original(_post(1002, "4コママンガ第393話の呼称に誤りがございました。修正した画像を再度投稿させていただきます。"))
    assert found is not None and found["correction"]
    entry = apply_original(LATEST, found)
    assert entry is not None
    assert (entry["title"], entry["date"], entry["rev"]) == ("うっかり連動", 50, 1)
    assert entry["url"] == "https://x.com/pj_sekai/status/1002"


def test_a_number_that_does_not_fit_is_refused() -> None:
    def refused(text: str) -> bool:
        found = parse_original(_post(1003, text))
        assert found is not None
        return apply_original(LATEST, found) is None

    # the account once numbered 6 as 5 again, and collaborations count from 1
    assert refused("4コマ 第393話「別の題」")
    assert refused("4コマ 第1話「コラボ篇」")
    assert refused("4コマ 第900話「遠すぎる」")
    assert not refused("4コマ 第394話「次の話」")


class _Client:
    async def __aenter__(self) -> _Client:
        return self

    async def __aexit__(self, *_: object) -> None:
        return None


def _run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pages: list[list[dict[str, Any]]], failing: str = "") -> tuple[Any, int]:
    path = tmp_path / "originals.json"
    if not path.exists():
        path.write_text(json.dumps(LATEST), encoding="utf-8")
    asked = 0

    async def fake_json(_client: Any, _url: str, *, params: dict[str, str] | None = None, **_: Any) -> dict[str, Any]:
        nonlocal asked
        asked += 1
        index = int(params["cursor"]) if params else 0
        return {"results": pages[index] if index < len(pages) else [], "cursor": {"bottom": str(index + 1)}}

    async def fake_bytes(_client: Any, url: str, **_: Any) -> bytes:
        if failing and failing in url:
            raise RuntimeError("no picture")
        buffer = BytesIO()
        Image.new("RGB", (12, 40)).save(buffer, format="PNG")
        return buffer.getvalue()

    monkeypatch.setattr(manga_originals, "get_json", fake_json)
    monkeypatch.setattr(manga_originals, "get_bytes", fake_bytes)
    monkeypatch.setattr(manga_originals, "create_async_client", _Client)
    monkeypatch.setattr(manga_originals, "PAGE_PAUSE_SECONDS", 0)
    return asyncio.run(manga_originals.update_manga_originals(path, tmp_path / "jp")), asked


def test_reads_back_to_the_newest_known_post_and_stores_oldest_first(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pages = [
        [_post(1020, "4コマ 第395話「二つ目」"), _post(1015, "お知らせ")],
        [_post(1010, "4コマ 第394話「一つ目」"), _post(1000, "4コマ 第393話「うっかり連動」")],
        [_post(900, "4コマ 第392話「演出家マジック」")],
    ]
    stats, asked = _run(tmp_path, monkeypatch, pages)
    assert stats == {"originals_total": 4, "added": 2, "replaced": 0, "skipped": 0}
    assert asked == 2
    stored = json.loads((tmp_path / "originals.json").read_text(encoding="utf-8"))
    assert list(stored) == ["395", "394", "393", "392"]
    assert (tmp_path / "jp" / "394.webp").exists() and (tmp_path / "jp" / "395.webp").exists()


def test_a_failed_picture_is_tried_again_on_the_next_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    new = [_post(1030, "4コマ 第396話「三つ目」"), _post(1020, "4コマ 第395話「二つ目」"), _post(1010, "4コマ 第394話「一つ目」")]
    pages = [[*new, _post(1000, "旧")]]
    with pytest.raises(RuntimeError, match="no picture"):
        _run(tmp_path, monkeypatch, pages, failing="P1020")
    assert next(iter(json.loads((tmp_path / "originals.json").read_text(encoding="utf-8")))) == "394"
    stats, _ = _run(tmp_path, monkeypatch, pages)
    assert stats["added"] == 2


def test_an_empty_timeline_is_an_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(RuntimeError, match="empty"):
        _run(tmp_path, monkeypatch, [[]])
