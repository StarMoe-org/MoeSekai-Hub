from typing import Any

from src.tasks.manga import build_metadata_to_persist, merge_with_previous, parse_manga_item, parse_title_and_number


def _post(post_id: str, text: str, picture: str = "https://i0.hdslb.com/a.png") -> dict[str, Any]:
    opus = {"summary": {"text": text}, "pics": [{"url": picture}], "jump_url": f"//www.bilibili.com/opus/{post_id}"}
    return {
        "id_str": post_id,
        "modules": {"module_dynamic": {"major": {"opus": opus}}, "module_author": {"pub_ts": 100}},
    }


def test_build_metadata_to_persist_keeps_old_url_when_changed_url_download_failed() -> None:
    previous_metadata = {
        "10": {
            "id": 10,
            "title": "旧标题",
            "manga": "https://example.com/old.png",
            "date": 1,
            "url": "https://example.com/opus/10",
            "contributors": {},
        }
    }
    latest_metadata = {
        "10": {
            "id": 10,
            "title": "新标题",
            "manga": "https://example.com/new.png",
            "date": 2,
            "url": "https://example.com/opus/10-new",
            "contributors": {"翻译": "A"},
        }
    }

    persisted = build_metadata_to_persist(latest_metadata, previous_metadata, {10})

    assert persisted["10"]["manga"] == "https://example.com/old.png"
    assert persisted["10"]["title"] == "新标题"
    assert persisted["10"]["date"] == 2


def test_build_metadata_to_persist_uses_latest_when_not_failed() -> None:
    previous_metadata = {
        "10": {"id": 10, "manga": "https://example.com/old.png"},
    }
    latest_metadata = {
        "10": {"id": 10, "manga": "https://example.com/new.png"},
    }

    persisted = build_metadata_to_persist(latest_metadata, previous_metadata, set())
    assert persisted["10"]["manga"] == "https://example.com/new.png"


def test_title_is_what_the_quotes_hold() -> None:
    assert parse_title_and_number("公开✨\n第391话「千姿百态」") == (391, "千姿百态")
    assert parse_title_and_number("第285话联动特别篇「魔法与科学」") == (285, "魔法与科学")
    assert parse_title_and_number("第43话「#生日 #跟朋友一起 」") == (43, "#生日 #跟朋友一起")


def test_a_number_without_a_quoted_title_is_a_notice() -> None:
    assert parse_title_and_number("四格漫画第70话后记 https://example.com") is None
    assert parse_title_and_number("本期活动的第145话将推迟至明天发布，感谢大家的理解与支持！\n\n第146话「那时的我」") == (146, "那时的我")


def test_first_strips_are_read_by_post_and_other_series_left_out() -> None:
    second = parse_manga_item(_post("441496657778216734", "第二话「偶像练习 谈话篇」 #初音未来#"))
    assert second is not None and (second["id"], second["title"]) == (2, "偶像练习 谈话篇")

    first = parse_manga_item(_post("440789139224781876", "第一话「姐姐诞生？」 #SEKAI四格漫画#"))
    assert first is not None and first["manga"].endswith("975e4fffaddb2e03745a5122ea4169de8611e86c.jpg")

    assert parse_manga_item(_post("841396999692484608", "第3话 「喜欢的口味篇」 #SEKAI四格漫画#")) is None
    assert parse_manga_item(_post("1", "第3话「没有话题」")) is None


def test_strips_missing_from_one_feed_run_are_kept() -> None:
    merged = merge_with_previous({"3": {"id": 3, "title": "新"}}, {"10": {"id": 10}, "3": {"id": 3, "title": "旧"}})
    assert list(merged) == ["10", "3"]
    assert merged["3"]["title"] == "新"


def test_rev_rises_only_when_a_picture_is_replaced() -> None:
    previous = {
        "1": {"id": 1, "manga": "https://example.com/a.png"},
        "2": {"id": 2, "manga": "https://example.com/b.png", "rev": 2},
        "3": {"id": 3, "manga": "https://example.com/c.png", "rev": 1},
        "4": {"id": 4, "manga": "https://example.com/d.png"},
    }
    latest = {
        "1": {"id": 1, "manga": "https://example.com/a2.png"},
        "2": {"id": 2, "manga": "https://example.com/b.png"},
        "3": {"id": 3, "manga": "https://example.com/c2.png"},
        "4": {"id": 4, "manga": "https://example.com/d.png"},
    }
    persisted = build_metadata_to_persist(latest, previous, {3})
    assert [persisted[key].get("rev") for key in "1234"] == [1, 2, 1, None]
    assert persisted["3"]["manga"] == "https://example.com/c.png"
