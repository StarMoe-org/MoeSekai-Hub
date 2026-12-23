from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from src.tasks import masterdata_summary as task
from src.tasks.masterdata_terms import CHARACTER_NAMES, GROUP_LABELS
from src.tasks.story_summary import LLMConfig

SHA = "a" * 40
_REAL_FETCH_DIFF = task._fetch_diff
LLM = LLMConfig(api_key="k", base_url="https://llm.test/v1", model="test-model")
NAMES = task.NameTable({"events": {"ともに": "携手"}, "gachas": {}, "cards": {"プレゼント": "礼物"}})


def _file(name: str, *, core: bool = False, folder: str = "master") -> dict[str, Any]:
    return {"path": f"{folder}/{name}", "name": name, "status": "modified", "additions": 1, "deletions": 0, "isCore": core}


def _diff(**overrides: Any) -> dict[str, Any]:
    diff: dict[str, Any] = {
        "server": "jp",
        "sha": SHA,
        "dataVersion": "7.2.0.30",
        "committedAt": "2026-12-20T12:15:56Z",
        "entityGroups": [
            {
                "key": "events",
                "addedCount": 1,
                "modifiedCount": 0,
                "removedCount": 0,
                "items": [{"id": "230", "changeType": "added", "title": "ともに", "startAt": 1797832800000, "endAt": 1798199999000}],
            },
            {
                "key": "eventStories",
                "addedCount": 2,
                "modifiedCount": 0,
                "removedCount": 0,
                "items": [
                    {"id": "230", "changeType": "added", "title": "Event #230 Story", "subtitle": "20 episodes"},
                    {"id": "231", "changeType": "added", "title": "Event #231 Story", "subtitle": "8 episodes"},
                ],
            },
            {
                "key": "cards",
                "addedCount": 1,
                "modifiedCount": 0,
                "removedCount": 0,
                "items": [{"id": "1513", "changeType": "added", "title": "プレゼント", "characterId": 23, "rarity": "rarity_birthday"}],
            },
            {
                "key": "costume3ds",
                "addedCount": 1717,
                "modifiedCount": 0,
                "removedCount": 0,
                "items": [{"id": str(i), "changeType": "added", "title": f"衣装{i // 3}"} for i in range(30)],
            },
        ],
        "files": [_file("events.json", core=True), _file("appeals.json"), _file("7.2.0.30.json", folder="versions")],
    }
    diff.update(overrides)
    return diff


def _answer(**overrides: Any) -> dict[str, Any]:
    answer = {
        "headline": "新增活动「携手」.",
        "highlights": ["新增 1,717 件 3D 服装", "镜音连的新卡牌「礼物」登场"],
        "sections": {"events": ["活动「携手」于12月21日开始"], "unknown": ["不该出现"]},
    }
    answer.update(overrides)
    return answer


def test_terms_cover_every_locale_and_group() -> None:
    for locale in task.LOCALES:
        assert len(CHARACTER_NAMES[locale]) == 26
        assert set(GROUP_LABELS[locale]) == set(task._GROUP_CATEGORIES)
        for texts in task._RULE_TEXTS.values():
            assert len(texts[locale]) == 2


@pytest.mark.parametrize(
    ("files", "groups", "expected"),
    [
        ([_file("compactCards.json")], [], "compact"),
        ([_file("compactCards.json"), _file("current_version.json", folder="versions")], [], "compact"),
        ([_file("current_version.json", folder="versions")], [], "versions"),
        ([_file("compactCards.json"), _file("appeals.json")], [], "minor"),
        ([_file("appeals.json")], [{"key": "unknown", "items": []}], "minor"),
        ([_file("compactCards.json")], [{"key": "cards", "items": []}], None),
    ],
)
def test_classify_rule(files: list[dict[str, Any]], groups: list[dict[str, Any]], expected: str | None) -> None:
    assert task.classify_rule({"files": files, "entityGroups": groups}) == expected


def test_digest_uses_site_names_only_for_the_chinese_reader_of_the_jp_server() -> None:
    digest = task.build_digest(_diff(), "zh-CN", NAMES)
    assert digest["groups"]["events"]["items"][0]["name"] == "携手"
    assert digest["groups"]["cards"]["items"][0] == {
        "change": "added",
        "name": "礼物",
        "character": "镜音连",
        "rarity": "周年",
    }
    # 剧情用活动名；没有活动名的只计数
    assert digest["groups"]["eventStories"]["added"] == 2
    assert digest["groups"]["eventStories"]["items"] == [{"change": "added", "name": "携手", "length": "20话"}]
    assert task.build_digest(_diff(), "zh-TW", NAMES)["groups"]["events"]["items"][0]["name"] == "ともに"
    assert task.build_digest(_diff(server="cn"), "zh-CN", NAMES)["groups"]["events"]["items"][0]["name"] == "ともに"


def test_digest_dates_follow_the_server_and_bulk_groups_are_sampled() -> None:
    digest = task.build_digest(_diff(), "en-US", NAMES)
    assert digest["groups"]["events"]["items"][0]["start"] == "December 21"
    assert task.build_digest(_diff(server="en"), "en-US", NAMES)["groups"]["events"]["items"][0]["start"] == "December 20"
    older = _diff(committedAt="2025-12-20T12:15:56Z")
    dates = {locale: task.build_digest(older, locale, NAMES)["groups"]["events"]["items"][0]["start"] for locale in task.LOCALES}
    assert dates == {
        "zh-CN": "2026年12月21日",
        "zh-TW": "2026年12月21日",
        "en-US": "December 21, 2026",
        "ja-JP": "2026年12月21日",
        "ko-KR": "2026년 12월 21일",
    }
    costumes = digest["groups"]["costume3ds"]
    assert costumes["added"] == 1717
    assert [item["name"] for item in costumes["items"]] == [f"衣装{i}" for i in range(4)]
    assert "modified" not in costumes


def test_a_translated_name_with_another_year_is_not_used() -> None:
    names = task.NameTable({"cards": {"Happy！！２０２６": "Happy！！2027", "いい１枚": "一张好照片", "記念2026": "纪念2026"}})
    assert task._display_name("cards", "Happy！！２０２６", "jp", "zh-CN", names) == "Happy！！２０２６"
    assert task._display_name("cards", "いい１枚", "jp", "zh-CN", names) == "一张好照片"
    assert task._display_name("cards", "記念2026", "jp", "zh-CN", names) == "纪念2026"


def test_modified_entries_are_only_counted() -> None:
    group = {"key": "musics", "addedCount": 0, "modifiedCount": 8, "removedCount": 0}
    items = [{"id": "1", "changeType": "modified", "title": "曲", "changedFields": ["seq"]}]
    digest = task.build_digest(_diff(entityGroups=[{**group, "items": items}]), "zh-CN", NAMES)
    assert digest["groups"] == {"musics": {"label": "歌曲", "modified": 8, "items": []}}


def _items(group: dict[str, Any], **overrides: Any) -> list[dict[str, Any]]:
    diff = _diff(entityGroups=[*_diff()["entityGroups"][:1], group], **overrides)
    items: list[dict[str, Any]] = task.build_digest(diff, "zh-CN", NAMES)["groups"][group["key"]]["items"]
    return items


@pytest.mark.parametrize(
    ("key", "field", "is_told"),
    [
        ("cards", "releaseAt", True),
        ("musics", "publishedAt", True),
        ("gachas", "endAt", True),
        ("cards", "gachaPhrase", False),
        ("costume3ds", "startAt", False),
    ],
)
def test_which_changes_count_as_a_new_date(key: str, field: str, is_told: bool) -> None:
    item = {"id": "1", "changeType": "modified", "title": "名", "changedFields": [field], "startAt": 1797832800000}
    assert bool(_items({"key": key, "modifiedCount": 1, "items": [item]})) is is_told


def test_a_removed_entry_has_no_dates() -> None:
    gacha = {"id": "1", "changeType": "removed", "title": "招募", "startAt": 1797832800000, "endAt": 1798199999000}
    assert _items({"key": "gachas", "removedCount": 1, "items": [gacha]}) == [{"change": "removed", "name": "招募"}]


def test_an_event_that_only_closes_later_is_not_rescheduled() -> None:
    event = {"id": "230", "changeType": "modified", "title": "ともに", "startAt": 1797832800000, "endAt": 1798199999000}
    for field, expected in (("closedAt", []), ("aggregateAt", ["rescheduled"])):
        group = {"key": "events", "modifiedCount": 1, "items": [{**event, "changedFields": [field]}]}
        digest = task.build_digest(_diff(entityGroups=[group]), "zh-CN", NAMES)
        assert [item["change"] for item in digest["groups"]["events"]["items"]] == expected


def test_a_song_without_a_writer_has_none() -> None:
    song = {"id": "674", "changeType": "added", "title": "メドレー", "subtitle": "-"}
    assert _items({"key": "musics", "addedCount": 1, "items": [song]}) == [{"change": "added", "name": "メドレー"}]


def test_world_link_chapters_are_told_by_event_and_character() -> None:
    chapter = {"id": "9", "changeType": "added", "title": "World Link Event #230 · Ch.1", "characterId": 17, "detailPath": "/events/230"}
    other = {**chapter, "detailPath": "/events/999"}
    items = _items({"key": "worldBlooms", "addedCount": 2, "items": [chapter, other]})
    assert items == [{"change": "added", "name": "携手", "character": "宵崎奏"}]


def test_permanent_dates_and_nameless_entries_are_left_out() -> None:
    gacha = {"id": "1", "changeType": "added", "title": "常驻招募", "startAt": 1797832800000, "endAt": 4102412399000}
    costume = {"id": "2", "changeType": "added", "title": "#9045048"}
    groups = [
        {"key": "gachas", "addedCount": 1, "items": [gacha]},
        {"key": "costume3ds", "addedCount": 208, "items": [costume]},
    ]
    digest = task.build_digest(_diff(entityGroups=groups), "zh-CN", NAMES)
    assert digest["groups"]["gachas"]["items"] == [{"change": "added", "name": "常驻招募", "start": "12月21日"}]
    assert digest["groups"]["costume3ds"] == {"label": "3D 服装", "added": 208, "items": []}


def test_a_changed_date_is_told() -> None:
    item = {"id": "1", "changeType": "modified", "title": "招募", "changedFields": ["seq", "endAt"], "endAt": 1798199999000}
    group = {"key": "gachas", "addedCount": 0, "modifiedCount": 2, "removedCount": 0, "items": [item, {**item, "changedFields": ["seq"]}]}
    digest = task.build_digest(_diff(server="cn", entityGroups=[group]), "zh-CN", NAMES)
    assert digest["groups"]["gachas"] == {
        "label": "扭蛋",
        "modified": 2,
        "items": [{"change": "rescheduled", "name": "招募", "end": "12月25日"}],
    }


def test_find_unsupported_names_and_numbers() -> None:
    digest = task.build_digest(_diff(), "zh-CN", NAMES)
    assert task.find_unsupported("新增 1,717 件服装与活动「携手」", digest) == []
    assert task.find_unsupported("新增 1,718 件服装与活动「不存在的活动」", digest) == ["1718", "不存在的活动"]


def test_removed_is_not_ended() -> None:
    digest = task.build_digest(_diff(), "zh-CN", NAMES)
    for text in (
        "3款扭蛋已结束。",
        "同期有5个扭蛋结束。",
        "Three gachas have ended.",
        "ガチャ6件が終了しました。",
        "가챠 3종이 종료되었습니다.",
    ):
        assert task.find_unsupported(text, digest), text
    for text in ("于12月21日开放，至12月25日结束。", "5个扭蛋已下架。", "Three gachas were removed."):
        assert not task.find_unsupported(text, digest), text


def test_chinese_punctuation_is_full_width() -> None:
    assert task._clean_text("新增 2 个招募,并清理了旧条目:「礼物」", "zh-CN") == "新增 2 个招募，并清理了旧条目：「礼物」。"
    assert task._clean_text("Added 1,717 costumes, and more", "en-US") == "Added 1,717 costumes, and more."
    assert task._clean_text("共 1,717 件", "zh-CN") == "共 1,717 件。"
    assert task._clean_text("Song added", "en-US") == "Song added."
    assert task._clean_text(None, "en-US") == ""
    # 名称里的标点是名称的一部分
    assert task._clean_text("新增「¿幸福的芭蕾舞者?招募」,共 1 个", "zh-CN") == "新增「¿幸福的芭蕾舞者?招募」，共 1 个。"


def _stub_llm(monkeypatch: pytest.MonkeyPatch, answers: list[Any]) -> list[str]:
    prompts: list[str] = []

    async def fake(_config: LLMConfig, *, system_prompt: str, user_prompt: str, max_response_length: int) -> dict[str, Any]:
        prompts.append(user_prompt)
        answer = answers[min(len(prompts), len(answers)) - 1]
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(task, "_chat_completion_json", fake)
    return prompts


def test_ai_summary_is_ordered_and_labelled(monkeypatch: pytest.MonkeyPatch) -> None:
    _stub_llm(monkeypatch, [_answer()])
    summary = asyncio.run(task.generate_ai_summary(_diff(), "zh-CN", NAMES, LLM))
    assert summary["source"] == "ai"
    assert summary["model"] == "test-model"
    assert summary["sections"] == [{"category": "events", "title": "活动", "items": ["活动「携手」于12月21日开始。"]}]


def test_unsupported_answer_is_asked_again_with_the_reason(monkeypatch: pytest.MonkeyPatch) -> None:
    prompts = _stub_llm(monkeypatch, [_answer(headline="新增活动「不存在的活动」"), _answer()])
    summary = asyncio.run(task.generate_ai_summary(_diff(), "zh-CN", NAMES, LLM))
    assert summary["headline"].startswith("新增活动「携手」")
    assert "不存在的活动" in prompts[1]


def test_what_stays_unsupported_is_left_out_and_a_bad_headline_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    prompts = _stub_llm(monkeypatch, [_answer(highlights=["新增「不存在的活动」", "新增活动「携手」"])])
    summary = asyncio.run(task.generate_ai_summary(_diff(), "zh-CN", NAMES, LLM))
    assert len(prompts) == 3
    assert summary["highlights"] == ["新增活动「携手」。"]

    _stub_llm(monkeypatch, [_answer(headline="共 9999 项")])
    with pytest.raises(task.MasterdataSummaryError):
        asyncio.run(task.generate_ai_summary(_diff(), "zh-CN", NAMES, LLM))


def _stub_api(monkeypatch: pytest.MonkeyPatch, diff: dict[str, Any]) -> None:
    async def versions(_client: Any, server: str, _limit: int) -> list[dict[str, Any]]:
        if server == "en":
            raise task.MasterdataSummaryError("down")
        return [{"sha": SHA, "committedAt": "2026-12-20T12:15:56Z"}] if server == "jp" else []

    async def one(_client: Any, _server: str, _sha: str) -> dict[str, Any]:
        return diff

    async def names(_client: Any) -> task.NameTable:
        return NAMES

    monkeypatch.setattr(task, "_fetch_versions", versions)
    monkeypatch.setattr(task, "_fetch_diff", one)
    monkeypatch.setattr(task, "_fetch_names", names)


def test_missing_languages_are_filled_in_later(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _stub_api(monkeypatch, _diff())

    async def flaky(_diff_: dict[str, Any], locale: str, _names: Any, _config: LLMConfig) -> dict[str, Any]:
        if locale == "ko-KR" and not (tmp_path / "ok").exists():
            raise task.MasterdataSummaryError("nope")
        return {"source": "ai", "headline": locale, "highlights": ["x"], "sections": []}

    monkeypatch.setattr(task, "generate_ai_summary", flaky)
    first = asyncio.run(task.update_masterdata_summary(output_dir=tmp_path, llm_config=LLM))
    assert (first["summaries_written"], first["summaries_failed"], first["servers_failed"]) == (4, 1, 1)
    path = task.summary_path(tmp_path, "jp", SHA)
    assert list(json.loads(path.read_text())["summaries"]) == ["zh-CN", "zh-TW", "en-US", "ja-JP"]

    (tmp_path / "ok").touch()
    second = asyncio.run(task.update_masterdata_summary(output_dir=tmp_path, llm_config=LLM))
    assert (second["updates_pending"], second["summaries_written"]) == (1, 1)
    assert list(json.loads(path.read_text())["summaries"]) == list(task.LOCALES)
    assert asyncio.run(task.update_masterdata_summary(output_dir=tmp_path, llm_config=LLM))["updates_pending"] == 0


def test_update_without_game_content_never_calls_the_model(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _stub_api(monkeypatch, _diff(entityGroups=[], files=[_file("compactCards.json"), _file("compactGachas.json")]))
    prompts = _stub_llm(monkeypatch, [RuntimeError("must not be called")])
    stats = asyncio.run(task.update_masterdata_summary(servers=("jp",), output_dir=tmp_path))
    assert stats["summaries_written"] == 5
    assert prompts == []
    summary = json.loads(task.summary_path(tmp_path, "jp", SHA).read_text())["summaries"]["zh-CN"]
    assert summary["source"] == "fallback"
    assert "compactCards.json, compactGachas.json" in summary["highlights"][0]


def test_a_commit_without_changed_files_is_skipped_and_not_a_failure(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async def null_files(_client: Any, _url: str, **_kwargs: Any) -> dict[str, Any]:
        return {**_diff(), "files": None, "entityGroups": None}

    _stub_api(monkeypatch, _diff())
    monkeypatch.setattr(task, "get_json", null_files)
    monkeypatch.setattr(task, "_fetch_diff", _REAL_FETCH_DIFF)
    stats = asyncio.run(task.update_masterdata_summary(servers=("jp",), output_dir=tmp_path))
    assert (stats["summaries_written"], stats["summaries_failed"]) == (0, 0)
    assert not list(tmp_path.rglob("*.json"))


def test_a_language_that_hangs_does_not_hold_back_the_others(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _stub_api(monkeypatch, _diff())

    async def slow_korean(_diff_: dict[str, Any], locale: str, _names: Any, _config: LLMConfig) -> dict[str, Any]:
        if locale == "ko-KR":
            await asyncio.sleep(60)
        return {"source": "ai", "headline": locale, "highlights": ["x"], "sections": []}

    monkeypatch.setattr(task, "generate_ai_summary", slow_korean)
    monkeypatch.setattr(task, "_LOCALE_TIMEOUT_SECONDS", 0.05)
    stats = asyncio.run(task.update_masterdata_summary(servers=("jp",), output_dir=tmp_path, llm_config=LLM))
    assert (stats["summaries_written"], stats["summaries_failed"]) == (4, 1)


def test_an_unknown_commit_is_reported(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _stub_api(monkeypatch, _diff())
    with pytest.raises(task.MasterdataSummaryError, match="bbbb"):
        asyncio.run(task.update_masterdata_summary(servers=("jp",), shas=("bbbb",), output_dir=tmp_path))
