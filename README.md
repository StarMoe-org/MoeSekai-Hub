# Sekai Data Pipeline

统一仓库维护以下数据：

**日常维护**：
1. `eventID -> 哔哩哔哩链接` 映射
2. 四格漫画：资讯站汉化版与官方日文原版的元数据与图片
3. Haruki 音乐别名库（全量歌曲 ID）
4. PJSK B30 JP/CN CSV 与合并表
5. PJSK BGM / MySekai BGM 时长索引
6. PJSK 活动剧情摘要（AI生成的中文总结）
7. 日服 / 国际服 / 国服主数据更新摘要（AI 生成，五种语言）

## 目录结构

- `src/cli.py`：统一命令入口
- `src/tasks/event_bvid.py`：活动 B 站链接抓取与 eventID 映射
- `src/tasks/manga.py`：四格漫画（汉化版）元数据抓取与图片增量下载
- `src/tasks/manga_originals.py`：四格漫画日文原版，从官方账号的推文增量收录
- `src/tasks/music_alias.py`：Haruki 音乐别名抓取
- `src/tasks/b30_csv.py`：B30 JP/CN CSV 抓取与合并
- `src/tasks/bgm_duration.py`：BGM / MySekai BGM 时长增量索引
- `src/tasks/story_summary.py`：活动剧情摘要生成（基于LLM）
- `src/tasks/masterdata_summary.py`：主数据更新摘要生成（基于LLM）
- `src/tasks/masterdata_terms.py`：摘要使用的角色名与分类名（与 pjsk.moe 界面一致）
- `data/event_bvid/events_bilibili.json`：活动映射主文件
- `data/event_bvid/unmatched_events.json`：未匹配活动清单
- `data/music_alias/music_aliases.json`：音乐别名主文件
- `data/bgm_duration/bgm_durations.json`：BGM / MySekai BGM 时长索引
- `data/pjskb30/jp_chart.csv`：B30 日服原表
- `data/pjskb30/cn_chart.csv`：B30 国服原表
- `data/pjskb30/merged_chart.csv`：B30 合并表（不附加 `server` 字段）
- `mangas/mangas.json`、`mangas/*.webp`：四格漫画汉化版（WebP 格式，下载时实时转码），编号与官方话数一致
- `mangas/originals.json`、`mangas/jp/*.webp`：同一编号的日文原版；尚无汉化的话数只在这里出现
- `mangas/specials.json`：没有正式话数的四格（开服前的宣传四格、联动与特别篇），两种语言的图片同样放在 `mangas/` 与 `mangas/jp/`，文件名为条目的 `id`
- 以上条目的 `rev` 表示图片替换过几次，CDN 按地址缓存一年，取图时带上 `?v={rev}`
- `story/detail/event_*.json`：活动剧情摘要（中文总结）
- `data/masterdata_summary/{jp,en,cn}/<commit sha>.json`：主数据更新摘要
- `guides/guides-index.json`：攻略文章索引
- `guides/**/*.md`：攻略 Markdown 文件（按分类子目录组织）

## 本地使用

```bash
uv sync
uv run python -m src.cli update-event-bvid
uv run python -m src.cli update-manga
uv run python -m src.cli update-manga-originals
uv run python -m src.cli update-music-alias
uv run python -m src.cli update-b30-csv
uv run python -m src.cli update-music-meta
uv run python -m src.cli update-bgm-duration
uv run python -m src.cli update-music-bpm
uv run python -m src.cli run-all
```

`update-manga` 可选读取环境变量 `BILIBILI_COOKIE`（私密仓库配置时使用）。

### 故事摘要生成

需要配置 LLM API：

```bash
export STORY_SUMMARY_API_KEY="your-api-key"
export STORY_SUMMARY_BASE_URL="https://api.openai.com/v1"  # 可选
export STORY_SUMMARY_MODEL="gpt-4.1-mini"  # 可选

# 生成最新活动摘要
uv run python -m src.cli update-story-summary

# 生成指定活动摘要
uv run python -m src.cli update-story-summary --event-id 123

# 生成指定范围的活动摘要（逗号分隔 id 或范围）
uv run python -m src.cli update-story-summary --event-ids 1,10-20,35

# 强制重新生成
uv run python -m src.cli update-story-summary --force

# 指定上游剧情仓库位置（默认 ./ProjectSekai-story，亦可用 PJSK_STORY_DIR 环境变量）
uv run python -m src.cli update-story-summary --story-dir /path/to/ProjectSekai-story

# 指定剧情原文语言（默认 jp；亦可用 PJSK_STORY_LANG 环境变量）
uv run python -m src.cli update-story-summary --story-lang cn

# 严格模式：只读所选语言，该语言未收录的活动直接跳过（不回退 jp）
uv run python -m src.cli update-story-summary --story-lang cn --story-lang-strict
```

### 主数据更新摘要生成

与活动剧情摘要共用 `STORY_SUMMARY_*` 配置。更新列表与差异取自 `pjsk.moe/api/masterdata-diff`，默认检查每个服最近 20 次更新，只补缺少的（用 `--sha` 可指定最近 50 次以内的更新）：

```bash
# 补齐缺少的摘要（每次最多 12 个更新）
uv run python -m src.cli update-masterdata-summary

# 只处理指定服务器或指定提交（可只写 sha 开头几位）
uv run python -m src.cli update-masterdata-summary --server jp --sha c73f0fd2 --force
```

`.github/workflows/masterdata-summary-update.yml` 每小时运行一次。

### 漫画图片格式迁移

漫画图片以 WebP 格式存储。如需将历史 `mangas/*.png` 批量转换为 WebP，可使用迁移脚本：

```bash
uv run python scripts/convert_mangas_to_webp.py            # 转换并删除原 PNG
uv run python scripts/convert_mangas_to_webp.py --keep-png # 仅生成 WebP，保留原 PNG
```

## 数据格式

### `data/event_bvid/events_bilibili.json`

- 顶层：`generated_at`、`source`、`events`
- `events` 每项：`event_id`、`event_name`、`bilibili_url`、`bvid`、`match_status`
- 未匹配活动保留 `null` 链接与 `unmatched` 状态

### `data/music_alias/music_aliases.json`

- 顶层：`generated_at`、`source`、`musics`
- `musics` 每项：`music_id`、`title`、`aliases`
- 空别名保留为 `aliases: []`

### `data/pjskb30/merged_chart.csv`

- 列结构与源表一致：`Song,,Constant,Level,Note Count,Difficulty,Song ID,Notes`
- 合并规则：按顺序拼接 JP 行 + CN 行，不新增任何额外字段
- 校验规则：表头必须匹配；行数过小会报错并阻止落盘
- Song ID 纠正：对照日服 `musics.json` / `musicDifficulties.json`，日文歌名唯一对应另一首日服歌曲、当前 ID 的歌名不符、且音符数不能证明原 ID 正确时，改为歌名对应的 ID，并在日志中逐行列出；歌名留空或有错字、非日服 ID、同名歌曲一律不动。只改合并表，`jp_chart.csv` / `cn_chart.csv` 保留原表内容；日服数据取不到时跳过纠正，照常落盘

### `data/bgm_duration/bgm_durations.json`

- 顶层：`generated_at`、`source`、`total_indexed`、`total_recorded`、`tracks`、`failures`
- `tracks` 每项：`key`、`route`、`file_name`、`size`、`etag`、`last_modified`、`duration_seconds`、`duration_milliseconds`、`duration_source`、`duration_fetched_at`
- 索引来源：`storage2.pjsk.moe/sekai-jp-assets/` 的 `sound/scenario/bgm/` 与 `mysekai/sound/bgm/`
- 时长来源：从 `storage.pjsk.moe/sekai-jp-assets/{key}` 读取 MP3 头部解析；已有有效时长的 `key` 会复用缓存，重复 CI 不重新请求音频文件

### `data/masterdata_summary/{server}/{sha}.json`

- 顶层：`server`、`sha`、`data_version`、`committed_at`、`summaries`
- `summaries` 以 `zh-CN`、`zh-TW`、`en-US`、`ja-JP`、`ko-KR` 为键，每项：`source`、`model`、`generated_at`、`headline`、`highlights`、`sections`（`category`、`title`、`items`）
- `source` 为 `ai`（模型生成）或 `fallback`（没有游戏内容的更新，使用固定文字，不调用模型）
- 日服条目的简体中文名称取自本站译文，没有译文的保留原名；角色名取自固定表
- 校验规则：摘要里引用的名称与三位以上的数字必须能在差异数据中找到，否则重写，仍不符的条目会被去掉
- 某种语言生成失败时不写入，下次运行补齐

### `story/detail/event_*.json`

活动剧情摘要，包含：
- `event_id`：活动ID
- `title_jp`、`title_cn`：活动标题（日文/中文）
- `outline_jp`、`outline_cn`：活动简介（日文/中文）
- `summary_cn`：整体剧情概要（中文）
- `chapters`：章节列表，每章包含：
  - `chapter_no`：章节编号
  - `title_jp`、`title_cn`：章节标题（日文/中文）
  - `summary_cn`：章节剧情总结（中文）
  - `character_ids`：出场角色ID列表（保留字段，当前恒为空）
  - `image_url`：章节封面图片URL

数据来源：
- 剧情原文：直接从上游 [ci-ke/ProjectSekai-story](https://github.com/ci-ke/ProjectSekai-story) 仓库读取 `story_{lang}/event/{eventId:03d} {name}/{eventId:03d}-{chapter:02d} {title}.txt`，正文从登场角色行之后开始（本地路径由 `--story-dir` 指定或 `PJSK_STORY_DIR` 环境变量设置，默认 `ProjectSekai-story/`）
- 语言选择：`--story-lang` 支持 `jp`（默认）/ `cn` / `en` / `tw`，亦可用 `PJSK_STORY_LANG` 设置。上游仅 `jp` 为全量（215 个活动），`cn` 只覆盖较早的 179 个；默认非严格模式下所选语言缺失该话时逐话回退 `jp`，加 `--story-lang-strict` 则只读所选语言、缺失即跳过。`en` / `tw` 为实验性（摘要 prompt 按中日文原文调校）
- 活动简介与章节标题：优先从 txt 提取（中文版 txt 提供的标题/简介为官方汉化，LLM 直接采用；日文版 txt 提供原文），提取不到时回退 master 元数据
- 活动标题（日文）与元数据：`metadata.exmeaning.com/jp/master`
- 上游未收录的活动会跳过（计入 `skipped_missing`，不算失败），待上游更新后重试；多活动更新为并发执行（并发数 4）

## GitHub Actions

- `daily-update.yml`：每天 UTC `00:00`（北京时间 `08:00`），运行基础数据更新任务（活动B站链接、四格漫画、音乐别名、B30 合并表、音乐元数据、BGM 时长、音乐 BPM）
- `story-summary-update.yml`：每天 UTC `03:00`（北京时间 `11:00`），生成最新活动剧情摘要；支持手动触发（`workflow_dispatch`）时填写 `event_ids`（如 `1,10-20,35`，留空更新全部缺失）、`force`（强制重新生成）、`story_lang`（剧情原文语言，默认 `jp`）与 `story_lang_strict`（严格模式，缺失不回退 `jp`）。上游剧情仓库按所选语言稀疏拉取（仅 `story_{lang}/event`，非严格模式下额外拉取 `story_jp/event` 用于回退）。生成步骤带步骤级超时，超时/失败后提交步骤仍会执行，已完成的活动结果照常提交

## 主要数据来源

- 萌娘百科历史活动页（活动名 + B 站链接）
- `https://database.pjsekai.moe/events.json`
- B 站资讯站动态接口（四格漫画）
- `https://raw.githubusercontent.com/Team-Haruki/haruki-sekai-master/refs/heads/main/master/musics.json`
- `https://public-api.haruki.seiunx.com/alias/v1/music/{mid}`
- `https://storage2.pjsk.moe/sekai-jp-assets/`（BGM 对象索引）
- `https://storage.pjsk.moe/sekai-jp-assets/`（BGM MP3 头部读取）
- `https://docs.google.com/spreadsheets/d/1B8tX9VL2PcSJKyuHFVd2UT_8kYlY4ZdwHwg9MfWOPug/export?format=csv&gid=1855810409`
- `https://docs.google.com/spreadsheets/d/1Yv3GXnCIgEIbHL72EuZ-d5q_l-auPgddWi4Efa14jq0/export?format=csv&gid=182216`
- [ci-ke/ProjectSekai-story](https://github.com/ci-ke/ProjectSekai-story)（活动剧情原文 txt，多语言）
- `https://metadata.exmeaning.com/jp/master`（活动/章节元数据）
