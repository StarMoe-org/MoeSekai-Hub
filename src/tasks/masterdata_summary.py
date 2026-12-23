"""主数据更新摘要：为 JP / EN / CN 每次主数据更新生成五种语言的摘要，网站直接读取生成的文件。

更新列表与结构化差异来自 pjsk.moe 的 masterdata-diff 接口；LLM 与活动剧情摘要共用同一组配置
（STORY_SUMMARY_API_KEY / STORY_SUMMARY_BASE_URL / STORY_SUMMARY_MODEL）。
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import unicodedata
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from src.common.http import create_async_client, get_json
from src.common.io import read_json, utc_now_iso, write_json
from src.tasks.masterdata_terms import CHARACTER_NAMES, GROUP_LABELS
from src.tasks.story_summary import LLMConfig, _chat_completion_json, _resolve_llm_config

SERVERS = ("jp", "en", "cn")
LOCALES = ("zh-CN", "zh-TW", "en-US", "ja-JP", "ko-KR")

_API_BASE_URL = "https://pjsk.moe/api/masterdata-diff"
_TRANSLATION_BASE_URL = "https://translation.exmeaning.com/files/translation"
_DEFAULT_OUTPUT_DIR = Path("data/masterdata_summary")
_DEFAULT_VERSION_LIMIT = 20
_DEFAULT_MAX_UPDATES = 12
_MAX_CONCURRENCY = 4
_MAX_ATTEMPTS = 3
# 单个语言的总时限：一个语言卡住时，其余语言照常写入
_LOCALE_TIMEOUT_SECONDS = 300.0
# 接口单页上限；用于按提交查找较早的更新
_MAX_VERSION_LIMIT = 50
_MAX_RESPONSE_LENGTH = 12000

# 摘要中的日期按各服务器公告所用的时区换算
_SERVER_TIMEZONES = {
    "jp": ZoneInfo("Asia/Tokyo"),
    "en": ZoneInfo("America/Los_Angeles"),
    "cn": ZoneInfo("Asia/Shanghai"),
}
_SERVER_LABELS = {
    "zh-CN": {"jp": "日服", "en": "国际服", "cn": "国服"},
    "zh-TW": {"jp": "日服", "en": "國際服", "cn": "簡中服"},
    "en-US": {"jp": "JP server", "en": "EN server", "cn": "CN server"},
    "ja-JP": {"jp": "日本版", "en": "グローバル版", "cn": "中国本土版"},
    "ko-KR": {"jp": "일본 서버", "en": "글로벌 서버", "cn": "중국 서버"},
}
_LANGUAGE_NAMES = {
    "zh-CN": "Simplified Chinese (简体中文)",
    "zh-TW": "Traditional Chinese (繁體中文)",
    "en-US": "English",
    "ja-JP": "Japanese (日本語)",
    "ko-KR": "Korean (한국어)",
}

# 分类顺序即摘要中的显示顺序；值为网站使用的分类键
_GROUP_CATEGORIES = {
    "events": "events",
    "eventStories": "stories",
    "worldBlooms": "events",
    "gachas": "gachas",
    "cards": "cards",
    "musics": "musics",
    "virtualLives": "virtualLives",
    "stamps": "stamps",
    "costume3ds": "costumes",
    "mysekaiFixtures": "mysekai",
    "honors": "honors",
}
# 一次更新可能有上千条的分类：只给少量名称作例子，其余只报数量
_BULK_GROUP_EXAMPLES = {"costume3ds": 4, "mysekaiFixtures": 4, "honors": 0}
_CORE_GROUP_ITEMS = 30
# 常驻内容的结束日期写在很多年以后（如 2099 年），不当作日期
_PERMANENT_YEARS = 10
# 决定摘要里开始与结束日期的字段；活动的结束日期取 aggregateAt，closedAt 只是兑换截止等收尾时间
_SCHEDULE_FIELDS = {"startAt", "endAt", "aggregateAt", "publishedAt", "releaseAt", "chapterStartAt"}
_DATED_GROUPS = ("events", "gachas", "cards", "musics", "virtualLives", "worldBlooms")

# 生日稀有度：虚拟歌手（ID 21 起）过的是周年
_FIRST_VIRTUAL_SINGER_ID = 21
# 摘要数据中「歌曲作者」的键名；用各语言自己的词，免得模型把英文键名写进正文
_WRITER_KEYS = {"zh-CN": "创作者", "zh-TW": "創作者", "en-US": "songwriter", "ja-JP": "制作", "ko-KR": "작곡"}
_EPISODE_FORMATS = {"zh-CN": "{}话", "zh-TW": "{}話", "en-US": "{} episodes", "ja-JP": "全{}話", "ko-KR": "{}화"}
_BIRTHDAY_LABELS = {
    "zh-CN": ("生日", "周年"),
    "zh-TW": ("生日", "週年"),
    "en-US": ("Birthday", "Anniversary"),
    "ja-JP": ("バースデー", "アニバーサリー"),
    "ko-KR": ("생일", "애니버서리"),
}

# 本站译名：主数据分类 -> (译文文件, 字段)
_TRANSLATED_GROUPS = {
    "events": ("events", "name"),
    "gachas": ("gacha", "name"),
    "cards": ("cards", "prefix"),
    "musics": ("music", "title"),
    "virtualLives": ("virtualLive", "name"),
    "stamps": ("sticker", "name"),
    "costume3ds": ("costumes", "name"),
    "mysekaiFixtures": ("mysekai", "fixtureName"),
}

_QUOTED_PATTERN = re.compile(r"「([^「」]+)」|『([^『』]+)』|《([^《》]+)》|“([^“”]+)”|\"([^\"]+)\"")
# 「移除」只表示不再列出（有些还没开始），不能写成「已结束」；「至某日结束」不在此列
_ENDED_PATTERN = re.compile(
    r"已经?结束|已結束|(?:扭蛋|招募|活动|个|款|项)结束|(?:轉蛋|活動|檔|項|個)結束|\b(?:has|have) ended\b|\bended\b|終了|종료"
)
_LONG_NUMBER_PATTERN = re.compile(r"\d{3,}")
_CJK = r"\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af"
_HALF_WIDTH_PUNCTUATION = {",": "，", ":": "：", ";": "；", "!": "！", "?": "？"}
# 引号内是名称，原样保留
_HALF_WIDTH_PATTERN = re.compile(
    r"「[^「」]*」|『[^『』]*』|《[^《》]*》|“[^“”]*”|"
    rf"(?<=[{_CJK}」』》”）\d])\s*([,:;!?])\s*(?=[{_CJK}「『《“（])"
)

_SYSTEM_PROMPT = """You write short update notices for Moesekai (pjsk.moe), a Project SEKAI database site.
You are given a JSON digest of what one master data update changed on one game server. Write the notice in {language}, for players.

Rules:
1. State only what the digest says. Do not guess what a card does, who sings a song, or why something changed.
2. Copy every "name" exactly as it is written, inside {quotes}. Never translate, shorten or correct a name.
3. Copy "character", "{writer}", "rarity", "length" and dates exactly too, but without quotation marks.
   "{writer}" is who wrote the song, not who sings it.
4. "added", "modified" and "removed" are the real totals; "items" can be only examples.
   Give the total once and do not say that a list is partial.
   An item whose "change" is "rescheduled" was there before and now has these dates; what they were is not known.
   "removed" means taken out of the game's listings: never say that such an item ended or finished.
5. The update has already happened: write what it added in the past tense. Its dates can lie in the future.
6. Say nothing about what did not happen ("none were removed"). Never mention files, fields or other technical terms.
7. Write plain, natural sentences for players. No emoji, Markdown, exclamations or advice.
{extra}
Return only this JSON object:
{{
  "headline": "one sentence with what matters most to players",
  "highlights": ["2 to 5 short points, most important first; name what is new, not only how many"],
  "sections": {{"<key of a group in the digest>": ["1 to 6 points about that group"]}}
}}
Use only group keys that are in the digest. Do not repeat the server name or the version number in every point."""

_RULE_TEXTS = {
    "compact": {
        "zh-CN": (
            "本次更新没有新的游戏内容。",
            "上游只加入或更新了压缩版数据文件（{files}），内容与原有文件相同。",
        ),
        "zh-TW": (
            "本次更新沒有新的遊戲內容。",
            "上游只加入或更新了壓縮版資料檔案（{files}），內容與原有檔案相同。",
        ),
        "en-US": (
            "This update has no new game content.",
            "Only compact copies of existing data files were added or updated ({files}).",
        ),
        "ja-JP": (
            "今回の更新に新しいゲーム内容はありません。",
            "既存データの圧縮版ファイル（{files}）が追加・更新されただけです。",
        ),
        "ko-KR": (
            "이번 업데이트에는 새로운 게임 콘텐츠가 없습니다.",
            "기존 데이터의 압축본 파일({files})만 추가되거나 갱신되었습니다.",
        ),
    },
    "minor": {
        "zh-CN": ("本次更新没有新的活动、扭蛋、卡牌或歌曲。", "只调整了其他数据，共 {count} 个文件。"),
        "zh-TW": ("本次更新沒有新的活動、轉蛋、卡片或樂曲。", "只調整了其他資料，共 {count} 個檔案。"),
        "en-US": ("This update has no new events, gachas, cards or songs.", "Only other data was adjusted ({count} files)."),
        "ja-JP": (
            "今回の更新に新しいイベント・ガチャ・カード・楽曲はありません。",
            "その他のデータ（{count} ファイル）のみ調整されました。",
        ),
        "ko-KR": ("이번 업데이트에는 새로운 이벤트, 가챠, 카드, 악곡이 없습니다.", "기타 데이터만 조정되었습니다(파일 {count}개)."),
    },
    "versions": {
        "zh-CN": ("本次更新只改动了版本信息，没有新的游戏内容。", "数据版本：{version}"),
        "zh-TW": ("本次更新只變更了版本資訊，沒有新的遊戲內容。", "資料版本：{version}"),
        "en-US": ("Only the version information changed; there is no new game content.", "Data version: {version}"),
        "ja-JP": ("バージョン情報のみの更新で、新しいゲーム内容はありません。", "データバージョン：{version}"),
        "ko-KR": ("버전 정보만 변경되었으며 새로운 게임 콘텐츠는 없습니다.", "데이터 버전: {version}"),
    },
}


class MasterdataSummaryError(RuntimeError):
    """Raised when a summary cannot be produced for an update."""


@dataclass(frozen=True)
class NameTable:
    """本站的简体中文译名；键为日文原名。"""

    entries: dict[str, dict[str, str]] = field(default_factory=dict)

    def translate(self, group: str, title: str) -> str:
        return self.entries.get(group, {}).get(title, "").strip()


# ==================== 数据获取 ====================


async def _fetch_versions(client: httpx.AsyncClient, server: str, limit: int) -> list[dict[str, Any]]:
    payload = await get_json(client, f"{_API_BASE_URL}/versions", params={"server": server, "page": 1, "limit": limit})
    items = payload.get("items") if isinstance(payload, dict) else None
    # 接口对不认识的服务器会返回 jp 的列表
    if not isinstance(items, list) or payload.get("server") != server:
        raise MasterdataSummaryError(f"Unexpected version list for {server}")
    return [item for item in items if isinstance(item, dict) and isinstance(item.get("sha"), str)]


async def _fetch_diff(client: httpx.AsyncClient, server: str, sha: str) -> dict[str, Any]:
    payload = await get_json(client, f"{_API_BASE_URL}/diff", params={"server": server, "sha": sha})
    if not isinstance(payload, dict) or payload.get("sha") != sha or not isinstance(payload.get("files") or [], list):
        raise MasterdataSummaryError(f"Unexpected diff for {server} {sha[:8]}")
    # 没有变更文件时接口返回 null
    return {**payload, "files": payload.get("files") or [], "entityGroups": payload.get("entityGroups") or []}


async def _fetch_names(client: httpx.AsyncClient) -> NameTable:
    """译名取不到时照常生成，只是名称保留原文。"""
    entries: dict[str, dict[str, str]] = {}
    for group, (file_name, key) in _TRANSLATED_GROUPS.items():
        try:
            payload = await get_json(client, f"{_TRANSLATION_BASE_URL}/{file_name}.json")
            table = payload.get(key) if isinstance(payload, dict) else None
            entries[group] = {k: v for k, v in table.items() if isinstance(v, str)} if isinstance(table, dict) else {}
        except (httpx.HTTPError, ValueError) as exc:
            print(f"[masterdata-summary] no site names for {group}: {type(exc).__name__}")
    return NameTable(entries)


# ==================== 不需要模型的更新 ====================


def _is_compact_file(file: dict[str, Any]) -> bool:
    return str(file.get("name", "")).startswith("compact")


def _is_version_file(file: dict[str, Any]) -> bool:
    return str(file.get("path", "")).startswith("versions/")


def _content_files(diff: dict[str, Any]) -> list[dict[str, Any]]:
    return [file for file in diff.get("files", []) if isinstance(file, dict) and not _is_version_file(file)]


def classify_rule(diff: dict[str, Any]) -> str | None:
    """没有活动、卡牌等内容的更新返回说明文字的种类，否则返回 None。"""
    if any(isinstance(group, dict) and group.get("key") in _GROUP_CATEGORIES for group in diff.get("entityGroups") or []):
        return None
    rest = _content_files(diff)
    if not rest:
        return "versions"
    return "compact" if all(_is_compact_file(file) for file in rest) else "minor"


def build_rule_summary(diff: dict[str, Any], kind: str, locale: str) -> dict[str, Any]:
    headline, highlight = _RULE_TEXTS[kind][locale]
    files = ", ".join(str(file["name"]) for file in diff["files"] if _is_compact_file(file))
    return {
        "source": "fallback",
        "generated_at": utc_now_iso(),
        "headline": headline,
        "highlights": [highlight.format(files=files, version=diff.get("dataVersion", ""), count=len(_content_files(diff)))],
        "sections": [],
    }


# ==================== 提示词 ====================


def _format_date(timestamp: Any, *, server: str, locale: str, current_year: int) -> str | None:
    """各语言习惯的日期写法；与更新同年的省略年份。"""
    if not isinstance(timestamp, int) or timestamp <= 0:
        return None
    date = datetime.fromtimestamp(timestamp / 1000, _SERVER_TIMEZONES[server])
    if date.year >= current_year + _PERMANENT_YEARS:
        return None
    is_other_year = date.year != current_year
    if locale == "en-US":
        return f"{date:%B} {date.day}" + (f", {date.year}" if is_other_year else "")
    if locale == "ko-KR":
        return (f"{date.year}년 " if is_other_year else "") + f"{date.month}월 {date.day}일"
    return (f"{date.year}年" if is_other_year else "") + f"{date.month}月{date.day}日"


def _rarity_label(rarity: Any, character_id: Any, locale: str) -> str | None:
    if rarity == "rarity_birthday":
        return _BIRTHDAY_LABELS[locale][isinstance(character_id, int) and character_id >= _FIRST_VIRTUAL_SINGER_ID]
    match = re.fullmatch(r"rarity_(\d)", str(rarity))
    return f"★{match.group(1)}" if match else None


def _years(text: str) -> list[str]:
    return re.findall(r"20\d\d", unicodedata.normalize("NFKC", text))


def _display_name(group: str, title: str, server: str, locale: str, names: NameTable) -> str:
    if server == "jp" and locale == "zh-CN":
        translated = names.translate(group, title)
        # 国服沿用同名内容时会改年份（2026 -> 2027）；对日服来说那是另一个名称
        if translated and _years(translated) == _years(title):
            return translated
    return title


def _digest_item(
    group: str,
    item: dict[str, Any],
    *,
    server: str,
    locale: str,
    names: NameTable,
    event_names: dict[str, str],
    current_year: int,
) -> dict[str, Any] | None:
    change = item.get("changeType")
    if change == "modified":
        # 改期对玩家有用；其余修改多为排序、奖励等内部字段，只计数
        if group not in _DATED_GROUPS or not _SCHEDULE_FIELDS & set(item.get("changedFields") or []):
            return None
        change = "rescheduled"
    item_id = str(item.get("id", ""))
    title = str(item.get("title", "")).strip()
    result: dict[str, Any] = {"change": change}
    if group == "eventStories":
        # 接口给出的标题是编号；换成活动名，没有活动名的只计数
        if item_id not in event_names:
            return None
        result["name"] = event_names[item_id]
        episodes = re.match(r"\d+", str(item.get("subtitle", "")))
        if episodes:
            result["length"] = _EPISODE_FORMATS[locale].format(episodes.group())
        return result
    # 没有名称的服装只有「#编号」
    if not title or re.fullmatch(r"#\d+", title):
        return None
    if group == "worldBlooms":
        # 接口给出的标题是英文编号；换成所属活动名，章节由角色区分
        event_name = event_names.get(str(item.get("detailPath", "")).removeprefix("/events/"))
        if event_name is None:
            return None
        result["name"] = event_name
    else:
        result["name"] = _display_name(group, title, server, locale, names)
    character_id = item.get("characterId")
    if group in ("cards", "stamps", "worldBlooms") and isinstance(character_id, int) and 1 <= character_id <= len(CHARACTER_NAMES[locale]):
        result["character"] = CHARACTER_NAMES[locale][character_id - 1]
    if group == "cards":
        rarity = _rarity_label(item.get("rarity"), character_id, locale)
        if rarity is not None:
            result["rarity"] = rarity
    # 没有作者的歌曲在主数据里写作「-」
    if group == "musics" and item.get("subtitle") not in (None, "", "-"):
        result[_WRITER_KEYS[locale]] = item["subtitle"]
    for key, source in (("start", "startAt"), ("end", "endAt")):
        date = _format_date(item.get(source), server=server, locale=locale, current_year=current_year)
        # 被移除的条目不附日期：原定的日期会被写成已经举办过
        if date is not None and group in _DATED_GROUPS and change != "removed":
            result[key] = date
    return result


def build_digest(diff: dict[str, Any], locale: str, names: NameTable) -> dict[str, Any]:
    server = str(diff["server"])
    committed_at = datetime.fromisoformat(str(diff["committedAt"]).replace("Z", "+00:00"))
    current_year = committed_at.astimezone(_SERVER_TIMEZONES[server]).year
    groups = {str(group.get("key")): group for group in diff.get("entityGroups", []) if isinstance(group, dict)}
    event_names = {
        str(item.get("id")): _display_name("events", str(item.get("title", "")), server, locale, names)
        for item in groups.get("events", {}).get("items", [])
    }
    digest_groups: dict[str, Any] = {}
    for key in _GROUP_CATEGORIES:
        group = groups.get(key)
        if group is None:
            continue
        limit = _BULK_GROUP_EXAMPLES.get(key, _CORE_GROUP_ITEMS)
        items: list[dict[str, Any]] = []
        seen: set[str] = set()
        for raw in group.get("items", []):
            if len(items) >= limit:
                break
            item = _digest_item(key, raw, server=server, locale=locale, names=names, event_names=event_names, current_year=current_year)
            if item is None or (key in _BULK_GROUP_EXAMPLES and item["name"] in seen):
                continue
            seen.add(item["name"])
            items.append(item)
        counts = {name: group.get(f"{name}Count", 0) for name in ("added", "modified", "removed")}
        digest_groups[key] = {
            "label": GROUP_LABELS[locale][key],
            **{name: count for name, count in counts.items() if count},
            "items": items,
        }
    return {"server": _SERVER_LABELS[locale][server], "dataVersion": diff.get("dataVersion"), "groups": digest_groups}


def _system_prompt(locale: str) -> str:
    quotes = {"zh-CN": "「」", "zh-TW": "「」", "ja-JP": "「」"}.get(locale, "double quotation marks")
    extra = {
        "zh-CN": "8. 使用全角标点；日期与前后文字之间不加空格；写「新增」，不写「追加」；歌曲写作「由……创作」。\n"
        "9. 日期说的是内容何时出现：卡牌、歌曲写「于……登场」，扭蛋写「……开放」，活动与虚拟演唱会写「……举办」，不写「于……新增」。\n",
        "zh-TW": "8. 使用全形標點；日期與前後文字之間不加空格；寫「新增」，不寫「追加」；樂曲寫作「由……創作」。\n"
        "9. 日期說的是內容何時出現：卡片、樂曲寫「於……登場」，轉蛋寫「……開放」，活動與虛擬演唱會寫「……舉辦」，不寫「於……新增」。\n",
        "ja-JP": "8. 追加は「追加されました」、期間は「〜から〜まで開催」のように書く。\n",
    }.get(locale, "")
    return _SYSTEM_PROMPT.format(language=_LANGUAGE_NAMES[locale], quotes=quotes, writer=_WRITER_KEYS[locale], extra=extra)


# ==================== 核对与整理 ====================


def _comparable(text: str) -> str:
    return re.sub(r"\s+", "", text).casefold()


def _collect_names(digest: dict[str, Any]) -> set[str]:
    return {
        _comparable(str(value))
        for group in digest["groups"].values()
        for value in [
            group["label"],
            *(item[key] for item in group["items"] for key in ("name", "character", *_WRITER_KEYS.values()) if item.get(key)),
        ]
    }


def find_unsupported(text: str, digest: dict[str, Any]) -> list[str]:
    """文字里在摘要数据中找不到的名称与三位以上的数字。"""
    source = json.dumps(digest, ensure_ascii=False)
    numbers = set(_LONG_NUMBER_PATTERN.findall(source))
    problems = [number for number in _LONG_NUMBER_PATTERN.findall(re.sub(r"(?<=\d),(?=\d{3})", "", text)) if number not in numbers]
    names = _collect_names(digest)
    for groups in _QUOTED_PATTERN.findall(text):
        quoted = next(value for value in groups if value)
        if not any(_comparable(quoted) in name for name in names):
            problems.append(quoted)
    problems += _ENDED_PATTERN.findall(_QUOTED_PATTERN.sub("", text))
    return problems


def _clean_text(value: Any, locale: str) -> str:
    text = re.sub(r"\s+", " ", value).strip() if isinstance(value, str) else ""
    if locale in ("zh-CN", "zh-TW"):
        text = _HALF_WIDTH_PATTERN.sub(lambda match: _HALF_WIDTH_PUNCTUATION[match.group(1)] if match.group(1) else match.group(), text)
    if text and not re.search(r"[。.！!？?…]$", text):
        text += "。" if locale in ("zh-CN", "zh-TW", "ja-JP") else "."
    return text


def _clean_list(value: Any, locale: str, limit: int) -> list[str]:
    if not isinstance(value, list):
        return []
    return [text for text in (_clean_text(item, locale) for item in value) if text][:limit]


def _parse_summary(payload: dict[str, Any], digest: dict[str, Any], locale: str) -> dict[str, Any]:
    headline = _clean_text(payload.get("headline"), locale)
    highlights = _clean_list(payload.get("highlights"), locale, 6)
    if not headline or not highlights:
        raise MasterdataSummaryError("Model response has no headline or highlights")
    raw_sections = payload.get("sections")
    sections = []
    for key, group in digest["groups"].items():
        points = _clean_list(raw_sections.get(key), locale, 8) if isinstance(raw_sections, dict) else []
        if points:
            sections.append({"category": _GROUP_CATEGORIES[key], "title": group["label"], "items": points})
    return {"headline": headline, "highlights": highlights, "sections": sections}


def _unsupported_in_summary(summary: dict[str, Any], digest: dict[str, Any]) -> list[str]:
    texts = [summary["headline"], *summary["highlights"], *(item for section in summary["sections"] for item in section["items"])]
    return [problem for text in texts for problem in find_unsupported(text, digest)]


def _drop_unsupported(summary: dict[str, Any], digest: dict[str, Any]) -> dict[str, Any]:
    """去掉仍有问题的条目；标题有问题或没有剩下的要点则视为失败。"""
    highlights = [text for text in summary["highlights"] if not find_unsupported(text, digest)]
    if find_unsupported(summary["headline"], digest) or not highlights:
        raise MasterdataSummaryError("Model response names things that the update does not have")
    sections = [
        {**section, "items": [text for text in section["items"] if not find_unsupported(text, digest)]} for section in summary["sections"]
    ]
    return {**summary, "highlights": highlights, "sections": [section for section in sections if section["items"]]}


async def generate_ai_summary(diff: dict[str, Any], locale: str, names: NameTable, llm_config: LLMConfig) -> dict[str, Any]:
    digest = build_digest(diff, locale, names)
    user_prompt = json.dumps(digest, ensure_ascii=False)
    correction = ""
    summary: dict[str, Any] | None = None
    last_error: Exception | None = None
    for attempt in range(1, _MAX_ATTEMPTS + 1):
        try:
            payload = await _chat_completion_json(
                replace(llm_config, temperature=0.0 if attempt == 1 else 0.3),
                system_prompt=_system_prompt(locale),
                user_prompt=user_prompt + correction,
                max_response_length=_MAX_RESPONSE_LENGTH,
            )
            summary = _parse_summary(payload, digest, locale)
        except (httpx.HTTPError, RuntimeError, ValueError) as exc:
            last_error = exc
            continue
        problems = _unsupported_in_summary(summary, digest)
        if not problems:
            break
        correction = "\n\nYour last answer contained these, which the digest does not support: " + json.dumps(
            problems[:8], ensure_ascii=False
        )
    if summary is None:
        raise MasterdataSummaryError(f"No usable model response: {type(last_error).__name__}: {last_error}") from last_error
    return {
        "source": "ai",
        "model": llm_config.model,
        "generated_at": utc_now_iso(),
        **_drop_unsupported(summary, digest),
    }


# ==================== 流程 ====================


def summary_path(output_dir: Path, server: str, sha: str) -> Path:
    return output_dir / server / f"{sha}.json"


def _load_summaries(path: Path) -> dict[str, Any]:
    payload = read_json(path, default=None)
    summaries = payload.get("summaries") if isinstance(payload, dict) else None
    return dict(summaries) if isinstance(summaries, dict) else {}


async def _summarize_update(
    client: httpx.AsyncClient,
    version: dict[str, Any],
    *,
    server: str,
    output_dir: Path,
    names: NameTable,
    llm_config: LLMConfig | None,
    semaphore: asyncio.Semaphore,
    force: bool,
) -> tuple[int, int]:
    """补齐一次更新缺少的语言，返回 (写入的语言数, 失败的语言数)。"""
    sha = version["sha"]
    path = summary_path(output_dir, server, sha)
    summaries = {} if force else _load_summaries(path)
    missing = [locale for locale in LOCALES if locale not in summaries]
    diff = await _fetch_diff(client, server, sha)
    if not diff["files"]:
        # 上游暂时取不到差异，或提交确实为空：不写入，也不算失败
        print(f"[masterdata-summary] skip {server} {sha[:8]}: no changed files")
        return 0, 0
    rule = classify_rule(diff)

    async def run_one(locale: str) -> dict[str, Any]:
        if rule is not None:
            return build_rule_summary(diff, rule, locale)
        async with semaphore:
            return await asyncio.wait_for(
                generate_ai_summary(diff, locale, names, _resolve_llm_config(llm_config)), _LOCALE_TIMEOUT_SECONDS
            )

    results = await asyncio.gather(*(run_one(locale) for locale in missing), return_exceptions=True)
    failed = 0
    for locale, result in zip(missing, results, strict=True):
        if isinstance(result, BaseException):
            failed += 1
            print(f"[masterdata-summary] fail {server} {sha[:8]} {locale}: {type(result).__name__}: {result}")
        else:
            summaries[locale] = result
    written = len(missing) - failed
    if written:
        write_json(
            path,
            {
                "server": server,
                "sha": sha,
                "data_version": diff.get("dataVersion"),
                "committed_at": diff.get("committedAt"),
                "summaries": {locale: summaries[locale] for locale in LOCALES if locale in summaries},
            },
        )
        headline = next(iter(summaries.values()))["headline"]
        print(f"[masterdata-summary] done {server} {diff.get('dataVersion')} {sha[:8]} ({rule or 'ai'}): {headline}")
        _append_step_summary(server, diff, summaries)
    return written, failed


def _append_step_summary(server: str, diff: dict[str, Any], summaries: dict[str, Any]) -> None:
    summary_file = os.environ.get("GITHUB_STEP_SUMMARY", "").strip()
    if not summary_file:
        return
    lines = [f"## {server.upper()} {diff.get('dataVersion')} `{str(diff.get('sha'))[:8]}`"]
    for locale, summary in summaries.items():
        lines += [f"**{locale}** {summary['headline']}", *(f"- {text}" for text in summary["highlights"]), ""]
    with Path(summary_file).open("a", encoding="utf-8") as file:
        file.write("\n".join(lines) + "\n")


async def update_masterdata_summary(
    *,
    servers: tuple[str, ...] = SERVERS,
    shas: tuple[str, ...] | None = None,
    output_dir: Path = _DEFAULT_OUTPUT_DIR,
    version_limit: int = _DEFAULT_VERSION_LIMIT,
    max_updates: int = _DEFAULT_MAX_UPDATES,
    force: bool = False,
    llm_config: LLMConfig | None = None,
) -> dict[str, int]:
    """为还没有摘要的更新生成摘要，由新到旧，每次最多 max_updates 个。"""
    stats = {"updates_checked": 0, "updates_pending": 0, "summaries_written": 0, "summaries_failed": 0, "servers_failed": 0}
    async with create_async_client(timeout_seconds=90.0) as client:
        pending: list[tuple[str, dict[str, Any]]] = []
        for server in servers:
            try:
                versions = await _fetch_versions(client, server, version_limit if shas is None else _MAX_VERSION_LIMIT)
            except (httpx.HTTPError, ValueError, MasterdataSummaryError) as exc:
                stats["servers_failed"] += 1
                print(f"[masterdata-summary] fail {server}: {type(exc).__name__}: {exc}")
                continue
            for version in versions:
                if shas is not None and not version["sha"].startswith(shas):
                    continue
                stats["updates_checked"] += 1
                done = _load_summaries(summary_path(output_dir, server, version["sha"]))
                if force or any(locale not in done for locale in LOCALES):
                    pending.append((server, version))

        if shas is not None and not stats["updates_checked"]:
            raise MasterdataSummaryError(f"No such commit in the latest {_MAX_VERSION_LIMIT} updates: {', '.join(shas)}")
        stats["updates_pending"] = len(pending)
        pending.sort(key=lambda entry: str(entry[1].get("committedAt", "")), reverse=True)
        if not pending:
            return stats
        names = await _fetch_names(client)
        semaphore = asyncio.Semaphore(_MAX_CONCURRENCY)
        for server, version in pending[:max_updates]:
            try:
                written, failed = await _summarize_update(
                    client,
                    version,
                    server=server,
                    output_dir=output_dir,
                    names=names,
                    llm_config=llm_config,
                    semaphore=semaphore,
                    force=force,
                )
            except (httpx.HTTPError, ValueError, MasterdataSummaryError) as exc:
                written, failed = 0, len(LOCALES)
                print(f"[masterdata-summary] fail {server} {version['sha'][:8]}: {type(exc).__name__}: {exc}")
            stats["summaries_written"] += written
            stats["summaries_failed"] += failed
    return stats
