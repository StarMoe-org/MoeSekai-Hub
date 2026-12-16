from __future__ import annotations

import pytest

from src.tasks.b30_csv import (
    JpMusicIndex,
    SongIdFix,
    build_jp_music_index,
    fix_song_ids,
    merge_b30_csv_texts,
    parse_csv_rows,
)


def test_parse_csv_rows_strips_bom() -> None:
    csv_text = "\ufeffSong,,Constant\nA,Alpha,30.1\n"
    fields, rows = parse_csv_rows(csv_text)
    assert fields == ["Song", "", "Constant"]
    assert rows == [{"Song": "A", "": "Alpha", "Constant": "30.1"}]


def test_merge_b30_csv_texts_combines_without_server_column() -> None:
    header = "Song,,Constant,Level,Note Count,Difficulty,Song ID,Notes\n"
    jp_rows = [f"JP-{idx},JP-{idx},30.1,30,1000,Master,{idx},n{idx}\n" for idx in range(1, 101)]
    cn_rows = [f"CN-{idx},CN-{idx},29.8,29,900,Master,{1000 + idx},n{1000 + idx}\n" for idx in range(1, 6)]
    jp_text = header + "".join(jp_rows)
    cn_text = header + "".join(cn_rows)
    merged_text, jp_rows, cn_rows = merge_b30_csv_texts(jp_text, cn_text)

    assert jp_rows == 100
    assert cn_rows == 5

    header = merged_text.splitlines()[0]
    assert header == "Song,,Constant,Level,Note Count,Difficulty,Song ID,Notes"
    assert "server" not in header

    fields, rows = parse_csv_rows(merged_text)
    assert fields == ["Song", "", "Constant", "Level", "Note Count", "Difficulty", "Song ID", "Notes"]
    assert len(rows) == 105
    assert rows[0]["Song"] == "JP-1"
    assert rows[100]["Song"] == "CN-1"


def test_merge_b30_csv_texts_ignores_empty_trailing_column() -> None:
    header = "Song,,Constant,Level,Note Count,Difficulty,Song ID,Notes\n"
    cn_header = "Song,,Constant,Level,Note Count,Difficulty,Song ID,Notes,\n"
    jp_rows = [f"JP-{idx},JP-Alias-{idx},30.1,30,1000,Master,{idx},n{idx}\n" for idx in range(1, 101)]
    cn_rows = [f"CN-{idx},CN-Alias-{idx},29.8,29,900,Master,{1000 + idx},n{1000 + idx},\n" for idx in range(1, 6)]
    merged_text, jp_count, cn_count = merge_b30_csv_texts(header + "".join(jp_rows), cn_header + "".join(cn_rows))

    assert jp_count == 100
    assert cn_count == 5
    assert merged_text.splitlines()[0] == "Song,,Constant,Level,Note Count,Difficulty,Song ID,Notes"

    fields, rows = parse_csv_rows(merged_text)
    assert fields == ["Song", "", "Constant", "Level", "Note Count", "Difficulty", "Song ID", "Notes"]
    assert rows[100][""] == "CN-Alias-1"
    assert rows[100]["Notes"] == "n1001"


def test_merge_b30_csv_texts_drops_unnamed_trailing_columns_with_data() -> None:
    # The CN sheet keeps a side table of statistics in columns without a header
    # (since 1a61649 those columns are dropped whatever they hold).
    header = "Song,,Constant,Level,Note Count,Difficulty,Song ID,Notes\n"
    cn_header = "Song,,Constant,Level,Note Count,Difficulty,Song ID,Notes,,\n"
    jp_rows = [f"JP-{idx},JP-{idx},30.1,30,1000,Master,{idx},n{idx}\n" for idx in range(1, 101)]
    cn_rows = [f"CN-{idx},CN-{idx},29.8,29,900,Master,{1000 + idx},n{1000 + idx},28,0.707\n" for idx in range(1, 6)]
    merged_text, _, cn_count = merge_b30_csv_texts(header + "".join(jp_rows), cn_header + "".join(cn_rows))

    assert cn_count == 5
    assert merged_text.splitlines()[101] == "CN-1,CN-1,29.8,29,900,Master,1001,n1001"
    assert "0.707" not in merged_text


def test_merge_b30_csv_texts_rejects_named_trailing_column() -> None:
    header = "Song,,Constant,Level,Note Count,Difficulty,Song ID,Notes\n"
    cn_header = "Song,,Constant,Level,Note Count,Difficulty,Song ID,Notes,Server\n"
    jp_rows = [f"JP-{idx},JP-{idx},30.1,30,1000,Master,{idx},n{idx}\n" for idx in range(1, 101)]
    cn_rows = [f"CN-{idx},CN-{idx},29.8,29,900,Master,{1000 + idx},n{1000 + idx},cn\n" for idx in range(1, 6)]

    with pytest.raises(ValueError, match="header mismatch"):
        merge_b30_csv_texts(header + "".join(jp_rows), cn_header + "".join(cn_rows))


def test_merge_b30_csv_texts_rejects_mismatched_headers() -> None:
    jp_text = "Song,,Constant\nA,Alpha,30.1\n"
    cn_text = "Song,Constant\nB,29.8\n"
    with pytest.raises(ValueError, match="header mismatch"):
        merge_b30_csv_texts(jp_text, cn_text)


def test_merge_b30_csv_texts_rejects_html_block_page() -> None:
    blocked = "<!DOCTYPE html>\n<html>blocked</html>\n"
    with pytest.raises(ValueError, match="header mismatch"):
        merge_b30_csv_texts(blocked, blocked)


def test_merge_b30_csv_texts_rejects_too_few_rows() -> None:
    header = "Song,,Constant,Level,Note Count,Difficulty,Song ID,Notes\n"
    jp_text = header + "A,Alpha,30.1,30,1000,Master,1,n1\n"
    cn_text = header + "B,Beta,29.8,29,900,Master,2,n2\n"
    with pytest.raises(ValueError, match="row count too small"):
        merge_b30_csv_texts(jp_text, cn_text)


def _sheet_texts(cn_song_rows: list[str]) -> tuple[str, str]:
    header = "Song,,Constant,Level,Note Count,Difficulty,Song ID,Notes\n"
    jp_rows = [f"JP-{idx},JP-{idx},30.1,30,1000,Master,{9000 + idx},\n" for idx in range(1, 101)]
    filler = [f"CN-{idx},,29.8,29,900,Master,{1000 + idx},\n" for idx in range(1, 6)]
    return header + "".join(jp_rows), header + "".join(filler + cn_song_rows)


def _index() -> JpMusicIndex:
    musics = [
        {"id": 131, "title": "初音ミクの激唱"},
        {"id": 388, "title": "初音ミクの激唱"},
        {"id": 532, "title": "レイヤーノート"},
        {"id": 700, "title": "絶景"},
        {"id": 837, "title": "ミューテーション"},
        {"id": 841, "title": "ダンサーインザバニー"},
    ]
    difficulties = [
        {"musicId": 837, "musicDifficulty": "master", "totalNoteCount": 693},
        {"musicId": 837, "musicDifficulty": "expert", "totalNoteCount": 545},
        {"musicId": 841, "musicDifficulty": "master", "totalNoteCount": 891},
        {"musicId": 841, "musicDifficulty": "expert", "totalNoteCount": 657},
    ]
    return build_jp_music_index(musics, difficulties)


def _merged_ids(merged_text: str) -> dict[tuple[str, str], str]:
    _, rows = parse_csv_rows(merged_text)
    return {(row[""], row["Difficulty"]): row["Song ID"] for row in rows[105:]}


def test_merge_fixes_swapped_song_ids() -> None:
    jp_text, cn_text = _sheet_texts(
        [
            "Dancer in the Bunny,ダンサーインザバニー,30.3,30,891,Master,837,Dec 11\n",
            "Mutation,ミューテーション,28.4,28+,693,Master,841,Dec 14\n",
            "Dancer in the Bunny,ダンサーインザバニー,24.0,24,,Expert,837,\n",
            "Mutation,ミューテーション,23.0,23,545,Expert,841,\n",
        ]
    )
    fixes: list[SongIdFix] = []
    merged_text, _, _ = merge_b30_csv_texts(jp_text, cn_text, _index(), fixes)

    assert _merged_ids(merged_text) == {
        ("ダンサーインザバニー", "Master"): "841",
        ("ミューテーション", "Master"): "837",
        ("ダンサーインザバニー", "Expert"): "841",
        ("ミューテーション", "Expert"): "837",
    }
    assert [(fix.row, fix.old_id, fix.new_id) for fix in fixes] == [
        (106, 837, 841),
        (107, 841, 837),
        (108, 837, 841),
        (109, 841, 837),
    ]


def test_merge_leaves_uncertain_rows_alone() -> None:
    rows = [
        # misspelled name: matches no title
        "Layer Note,レイヤーノートー,21.8,21,500,Expert,532,\n",
        # blank name
        "Mutation,,28.4,28+,693,Master,841,\n",
        # CN-only id whose name equals a JP title
        "Zekkei,絶景,30.4,30,900,Master,11018,\n",
        # title shared by two JP songs
        "Gekishou,初音ミクの激唱,30.0,30,900,Master,532,\n",
        # the note count matches the current id: the name is the wrong part
        "Mutation,ダンサーインザバニー,28.4,28+,693,Master,837,\n",
    ]
    jp_text, cn_text = _sheet_texts(rows)
    fixes: list[SongIdFix] = []
    merged_text, _, _ = merge_b30_csv_texts(jp_text, cn_text, _index(), fixes)

    assert fixes == []
    assert merged_text == merge_b30_csv_texts(jp_text, cn_text)[0]


def test_merge_without_index_keeps_song_ids() -> None:
    jp_text, cn_text = _sheet_texts(["Mutation,ミューテーション,28.4,28+,693,Master,841,\n"])
    merged_text, _, _ = merge_b30_csv_texts(jp_text, cn_text)
    assert _merged_ids(merged_text) == {("ミューテーション", "Master"): "841"}


def test_normalized_title_ignores_width_and_spaces() -> None:
    index = build_jp_music_index([{"id": 1, "title": "Tell Your World"}, {"id": 2, "title": "ロキ"}])
    rows = [{"": "ｔｅｌｌ ｙｏｕｒｗｏｒｌｄ", "Song ID": "2", "Difficulty": "Master", "Note Count": ""}]
    fixes = fix_song_ids(rows, index)
    assert rows[0]["Song ID"] == "1"
    assert [(fix.old_id, fix.new_id) for fix in fixes] == [(2, 1)]
