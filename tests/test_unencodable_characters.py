"""その文字コードでは保存できない文字が本文にあるときの案内のテスト.

機能 8 は「読み込んだときの文字コードを保って保存する」ので、Shift-JIS の
実際のファイルに絵文字や ♡・— を貼り付けると保存できなくなる。これ自体は
仕様どおりだが、以前は「cp932 では表現できない文字 '♡' が含まれています」と
言うだけで、**長いファイルのどこにあるのかを探す手立てが無かった**。

ここでは「何行目に何があるか」を伝え、その文字を選択した状態にする、という
案内の方を固定している。
"""

from __future__ import annotations

from pathlib import Path

import pytest
from PySide6.QtWidgets import QFileDialog

from editor_app import fileio
from editor_app.main_window import MainWindow


def edit_text(editor, text: str) -> None:
    """本文を書き換えて「未保存」状態にする（test_save_file.py と同じ）。"""
    editor.selectAll()
    editor.insertPlainText(text)


@pytest.fixture
def captured_message(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    """保存エラーのダイアログを (タイトル, 本文) として捕まえる。"""
    messages: list[tuple[str, str]] = []
    monkeypatch.setattr(
        "editor_app.file_commands.show_message_box",
        lambda _parent, _icon, title, text, *a, **k: messages.append((title, text)),
    )
    return messages


def make_sjis_file(path: Path, text: str, newline: str = "\n") -> Path:
    fileio.write_text_file(path, text, "cp932", newline)
    return path


# ----------------------------------------------------------------------
# fileio: 該当箇所の洗い出し
# ----------------------------------------------------------------------
def test_find_unencodable_lists_every_spot() -> None:
    text = "1行目\n2行目♡です\n3行目\n4行目🍣と—\n"
    spots, truncated = fileio.find_unencodable(text, "cp932")

    assert [char for _position, char in spots] == ["♡", "🍣", "—"]
    assert [text[position] for position, _char in spots] == ["♡", "🍣", "—"]
    assert truncated is False


def test_find_unencodable_stops_at_the_limit() -> None:
    """該当が多すぎる場合は打ち切り、「まだ先にもある」ことだけ伝える。"""
    spots, truncated = fileio.find_unencodable("♡" * 50, "cp932", limit=3)

    assert len(spots) == 3
    assert truncated is True


def test_a_run_of_unencodable_characters_comes_back_as_one_spot() -> None:
    """抜粋は 1 文字とは限らない（1 バイトの文字コードは続いた分をまとめる）。

    cp932・euc_jp・ISO-2022-JP は保存できない文字を**1 つずつ**知らせて
    くるが、**1 バイトの文字コード**では ``str.encode()`` が**続いた分を
    まとめて 1 件**にする。そういう文字コードは
    「日本語でも UTF-8 でもないファイル」に charset-normalizer が付ける
    （実測: cp1252 で書いたフランス語のファイルは ``cp1250`` と判定され、
    機能 8 はそれを保ったまま保存する）ので、実際に通る道である。
    """
    spots, truncated = fileio.find_unencodable("x♡♡y", "cp1250")

    assert [char for _position, char in spots] == ["♡♡"]
    assert truncated is False


def test_describe_char_leaves_a_run_of_characters_alone() -> None:
    """2 文字以上の抜粋を渡されても、そのまま返す（例外にしない）。

    ``unicodedata.category()`` は 1 文字しか受け取らないので、長さを見ずに
    渡すと ``TypeError`` になる。落ちる場所が**「保存できません」の案内を
    組み立てている最中**なので、利用者は何を直せば保存できるのか分からない
    まま、未保存の編集内容を抱えることになる。
    """
    assert fileio.describe_char("♡♡") == "♡♡"
    # 1 文字のときは今までどおり（目に見えない文字には呼び名が付く）。
    assert fileio.describe_char("♡") == "♡"
    assert "U+3000" in fileio.describe_char("\u3000")


def test_save_lists_a_run_of_unencodable_characters(
    window: MainWindow, tmp_path: Path, captured_message
) -> None:
    """続いた 2 文字も、まとめて 1 件として案内に出る（落ちない）。

    文字コードの判定は charset-normalizer の版で変わりうるので、
    ここでは 1 バイトの文字コードを明示的に持たせて経路だけを見る。
    """
    path = tmp_path / "西欧.txt"
    fileio.write_text_file(path, "Cafe creme\n", "cp1250", "\n")
    editor = window.open_path(path)
    editor.encoding = "cp1250"
    edit_text(editor, "line1\nline2 ♡♡\n")

    assert window.save_editor(editor) is False

    title, text = captured_message[0]
    assert title == "保存できません"
    assert "該当する文字が 1 個あります" in text
    assert "2 行目: 「♡♡」" in text


def test_find_unencodable_returns_nothing_for_a_clean_text() -> None:
    assert fileio.find_unencodable("普通の日本語です\n", "cp932") == ([], False)


def test_encoding_error_carries_the_spots() -> None:
    with pytest.raises(fileio.EncodingError) as excinfo:
        fileio.encode_text("あ\nい♡う\n", "cp932", "\n")

    error = excinfo.value
    assert error.encoding == "cp932"
    assert [char for _position, char in error.spots] == ["♡"]
    assert error.truncated is False


def test_spot_positions_are_counted_on_the_lf_text() -> None:
    """位置は「改行を LF に統一した本文」の上で数える。

    ``encode_text`` は保存直前に改行を CRLF へ戻すが、その後の位置で
    返してしまうと、エディタ本文（改行は LF）の別の場所を指してしまう。
    """
    text = "1行目\n2行目\n3行目♡\n"
    with pytest.raises(fileio.EncodingError) as excinfo:
        fileio.encode_text(text, "cp932", "\r\n")

    (position, char), = excinfo.value.spots
    assert char == "♡"
    assert text[position] == "♡"


def test_describe_encoding_uses_a_familiar_name() -> None:
    assert fileio.describe_encoding("cp932") == "Shift-JIS (cp932)"
    # 表に無い文字コードはコーデック名のまま返す。
    assert fileio.describe_encoding("koi8-r") == "koi8-r"


# ----------------------------------------------------------------------
# MainWindow: 保存できなかったときの案内
# ----------------------------------------------------------------------
def test_save_reports_line_numbers_of_unencodable_characters(
    window: MainWindow, tmp_path: Path, captured_message
) -> None:
    path = make_sjis_file(tmp_path / "sample.txt", "1行目\n2行目\n3行目\n")
    editor = window.open_path(path)
    edit_text(editor, "1行目\n2行目♡\n3行目\n4行目🍣\n")

    assert window.save_editor(editor) is False

    title, text = captured_message[0]
    assert title == "保存できません"
    assert "Shift-JIS (cp932)" in text
    assert "該当する文字が 2 個あります" in text
    assert "2 行目: 「♡」" in text
    assert "4 行目: 「🍣」" in text


def test_save_selects_the_first_unencodable_character(
    window: MainWindow, tmp_path: Path, captured_message
) -> None:
    """最初の 1 つを選択しておく（利用者がそのまま打ち直せるように）。"""
    path = make_sjis_file(tmp_path / "選択.txt", "本文\n")
    editor = window.open_path(path)
    edit_text(editor, "1行目\n2行目♡です\n")

    assert window.save_editor(editor) is False
    assert editor.textCursor().selectedText() == "♡"


def test_selection_is_not_shifted_by_earlier_emoji(window: MainWindow) -> None:
    """BMP 外の文字が手前にあっても、選択位置がずれない。

    Python は絵文字を 1 文字、Qt は 2 と数えるため、数え方を直さずに
    カーソルへ渡すと、絵文字の数だけ後ろの文字を選んでしまう。
    ここでは選択そのものを直接確かめる（cp932 で表せない文字は
    どれも BMP 外か否かに関わらず「最初の 1 件」で止まるため）。
    """
    editor = window.current_editor()
    text = "🍣🍣あいう♡おわり\n"
    editor.insertPlainText(text)

    window._select_text_range(editor, text.index("♡"), "♡")
    assert editor.textCursor().selectedText() == "♡"

    window._select_text_range(editor, text.index("あ"), "あいう")
    assert editor.textCursor().selectedText() == "あいう"

    window._select_text_range(editor, 0, "🍣")
    assert editor.textCursor().selectedText() == "🍣"


def test_save_centers_the_unencodable_character_in_viewport(
    window: MainWindow, tmp_path: Path, captured_message
) -> None:
    """選んだ文字が、ビューポートの端に埋もれないこと。

    選択するだけでは足りない。``ensureCursorVisible()`` は最小限しか
    スクロールしないので、長いファイルの後ろの方にある文字へ飛ぶと
    **画面の一番下ぎりぎり**に来る。保存できない文字を直すのは
    「その 1 文字を見つけて打ち直す」作業なので、端に出されると前後の
    文脈が見えず、何を直せばよいのか分かりにくい。

    同じ配慮は検索のジャンプにもあり（``center_cursor_vertically()`` を
    検索と共用している。
    ``test_cross_tab_search.py::test_jump_to_match_centers_cursor_in_viewport``）、
    **検索側だけがテストで縛られていた**。こちらの経路
    （:meth:`~editor_app.file_commands.FileCommandsMixin._select_text_range`）
    からも中央寄せが外れないように縛る。
    """
    window.resize(500, 500)
    window.show()

    lines = [f"{i}行目の本文です\n" for i in range(300)]
    lines[250] = "ここに♡がある\n"
    path = make_sjis_file(tmp_path / "長い.txt", "本文\n")
    editor = window.open_path(path)
    edit_text(editor, "".join(lines))

    assert window.save_editor(editor) is False
    assert editor.textCursor().selectedText() == "♡"

    viewport_height = editor.viewport().height()
    cursor_y = editor.cursorRect().center().y()
    # 完全な中央でなくてもよいが、端（上下 20% の帯）には来ないこと。
    margin = viewport_height * 0.2
    assert margin < cursor_y < viewport_height - margin


def test_save_switches_to_the_tab_that_cannot_be_saved(
    window: MainWindow, tmp_path: Path, captured_message
) -> None:
    """裏のタブが保存できなかったときは、そのタブへ切り替えてから知らせる。

    ウィンドウを閉じるときの一括保存など、表に出ていないタブを保存する
    経路があるため（選択だけしても、そのタブが見えていないと意味がない）。
    """
    path = make_sjis_file(tmp_path / "裏.txt", "本文\n")
    hidden = window.open_path(path)
    edit_text(hidden, "うしろのタブ♡\n")

    front = window.new_file()
    assert window.current_editor() is front

    assert window.save_editor(hidden) is False
    assert window.current_editor() is hidden


def test_file_and_tab_are_left_untouched(
    window: MainWindow, tmp_path: Path, captured_message
) -> None:
    """保存できなかったときは、ファイルもタブの状態もそのまま。"""
    path = make_sjis_file(tmp_path / "無傷.txt", "元の内容\n")
    editor = window.open_path(path)
    edit_text(editor, "書き換え♡\n")

    assert window.save_editor(editor) is False
    assert path.read_bytes() == "元の内容\n".encode("cp932")
    assert editor.is_modified is True
    assert [p.name for p in tmp_path.iterdir()] == ["無傷.txt"]


def test_many_unencodable_characters_are_summarised(
    window: MainWindow, tmp_path: Path, captured_message
) -> None:
    """該当が多いときは、先頭だけ並べて残りは件数で伝える。"""
    path = make_sjis_file(tmp_path / "大量.txt", "本文\n")
    editor = window.open_path(path)
    edit_text(editor, "".join(f"{i}行目♡\n" for i in range(1, 40)))

    assert window.save_editor(editor) is False

    _title, text = captured_message[0]
    assert f"{fileio.MAX_UNENCODABLE_SPOTS} 個以上あります" in text
    # 並べるのは先頭の数件だけ（ダイアログが画面からはみ出さないように）。
    assert text.count(" 行目: ") == 5
    assert "…" in text


def test_save_as_reports_the_same_way(
    window: MainWindow, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, captured_message
) -> None:
    """「名前を付けて保存」でも同じ案内が出る（文字コードは引き継がれるため）。"""
    path = make_sjis_file(tmp_path / "元.txt", "本文\n")
    editor = window.open_path(path)
    edit_text(editor, "別名で保存♡\n")

    target = tmp_path / "別名.txt"
    monkeypatch.setattr(
        QFileDialog, "exec", lambda self: QFileDialog.DialogCode.Accepted
    )
    monkeypatch.setattr(QFileDialog, "selectedFiles", lambda self: [str(target)])

    assert window.save_editor_as(editor) is False
    assert not target.exists()
    assert captured_message[0][0] == "保存できません"


def test_utf8_files_are_not_affected(
    window: MainWindow, tmp_path: Path, captured_message
) -> None:
    """UTF-8 のファイルなら絵文字も ♡ もそのまま保存できる。"""
    path = tmp_path / "utf8.txt"
    path.write_text("本文\n", encoding="utf-8")
    editor = window.open_path(path)
    edit_text(editor, "絵文字🍣も♡も大丈夫\n")

    assert window.save_editor(editor) is True
    assert captured_message == []
    assert path.read_text(encoding="utf-8") == "絵文字🍣も♡も大丈夫\n"


def test_message_falls_back_to_the_raw_reason_without_spots(
    window: MainWindow, tmp_path: Path, captured_message
) -> None:
    """該当箇所を特定できなかった場合は、例外の文言をそのまま出すこと。

    ``find_unencodable`` が何も返さないのは通常は起きない（encode で
    失敗した以上どこかにある）が、受け皿として理由だけは必ず伝わるように
    してある。そこが空振りしていないことを固定しておく。
    """
    path = tmp_path / "sjis.txt"
    editor = window.open_path(make_sjis_file(path, "本文\n"))
    error = fileio.EncodingError("理由だけの例外です。", encoding="cp932")

    window._report_unencodable_characters(editor, path, error)

    title, text = captured_message[0]
    assert title == "保存できません"
    assert "理由だけの例外です。" in text
    assert "該当する文字が" not in text


def test_the_ellipsis_appears_when_there_are_more_than_listed_but_no_cutoff(
    window: MainWindow, tmp_path: Path, captured_message
) -> None:
    """**打ち切っていなくても**、並べた数より多ければ「…」で続きを示すこと。

    「…」は 2 つの理由の**どちらか**で出る:

    1. 見つけた件数が、並べる上限（``MAX_LISTED_UNENCODABLE_SPOTS`` = 5）
       より多い
    2. 探す方を打ち切った（``exc.truncated``）

    既にある :func:`test_many_unencodable_characters_are_summarised` は
    39 件のファイルなので**2 つとも成り立つ**場面しか見ていない。そこで
    ここでは **7 件**（並べる上限より多いが、探す上限
    ``MAX_UNENCODABLE_SPOTS`` = 20 には届かない＝打ち切っていない）で、
    理由 1 だけで「…」が出ることを縛る。

    これが無いと「件数が多いときだけ…」の判断が消えても気づけない——
    利用者には**並べた 5 件で全部**に見え、残り 2 件を直さずに保存を
    繰り返すことになる（見出しの件数は言っているが、一覧の見かけと
    食い違う）。
    """
    path = make_sjis_file(tmp_path / "七件.txt", "本文\n")
    editor = window.open_path(path)
    edit_text(editor, "".join(f"{i}行目♡\n" for i in range(1, 8)))

    assert window.save_editor(editor) is False

    _title, text = captured_message[0]
    # 打ち切っていない（「個以上」ではなく「個」）。
    assert "該当する文字が 7 個あります" in text
    assert "個以上" not in text
    assert text.count(" 行目: ") == 5
    assert "　　…" in text


def test_no_ellipsis_when_every_spot_is_listed(
    window: MainWindow, tmp_path: Path, captured_message
) -> None:
    """並べた一覧で**全部**なら、「…」を出さないこと。

    出しっぱなしにすると、全部直したのに「まだ先にもある」と読めてしまい、
    利用者は在りもしない 6 件目を探すことになる。「…」の**無い**ことを
    縛るテストはこれが 1 件目（87 回目の申し送り）。
    """
    path = make_sjis_file(tmp_path / "三件.txt", "本文\n")
    editor = window.open_path(path)
    edit_text(editor, "".join(f"{i}行目♡\n" for i in range(1, 4)))

    assert window.save_editor(editor) is False

    _title, text = captured_message[0]
    assert "該当する文字が 3 個あります" in text
    assert text.count(" 行目: ") == 3
    assert "　　…" not in text


def test_the_ellipsis_appears_when_the_unencodable_scan_was_cut_off(
    window: MainWindow, tmp_path: Path, captured_message, monkeypatch: pytest.MonkeyPatch
) -> None:
    """**探す方を打ち切った**ときも「…」を出すこと（``exc.truncated`` の番）。

    :func:`test_the_ellipsis_appears_when_there_are_more_than_listed_but_no_cutoff`
    の理由 2 の側。

    **いまの定数の組み合わせでは、この道は実際には通らない。** 探す上限
    (``MAX_UNENCODABLE_SPOTS`` = 20) が並べる上限
    (``MAX_LISTED_UNENCODABLE_SPOTS`` = 5) より大きいので、打ち切るほど
    見つかったときは必ず ``20 個 > 5 個`` で理由 1 の側が先に成り立つ。
    つまり ``or exc.truncated`` は**いまは効いていない**。

    それでも縛っておくのは、**並べる上限を探す上限まで上げたときに静かに
    壊れる**ところだから（そのとき打ち切ったことを伝えるのは
    ``truncated`` だけになる）。保存できない文字を全部直したつもりで
    保存を繰り返すことになるので、安全側に倒して縛っておく。

    実際には通らない道なので、``find_unencodable`` の結果を差し替えて
    「3 件だけ見つけて、そこで打ち切った」状態を作って測る。
    """
    path = make_sjis_file(tmp_path / "打ち切り.txt", "本文\n")
    editor = window.open_path(path)
    edit_text(editor, "1行目♡\n2行目♡\n3行目♡\n")

    monkeypatch.setattr(
        "editor_app.fileio.find_unencodable",
        lambda text, encoding, limit=fileio.MAX_UNENCODABLE_SPOTS: (
            [(3, "♡"), (9, "♡"), (15, "♡")],
            True,
        ),
    )

    assert window.save_editor(editor) is False

    _title, text = captured_message[0]
    # 並べた 3 件で spots は尽きている（理由 1 は成り立たない）。
    assert "該当する文字が 3 個以上あります" in text
    assert text.count(" 行目: ") == 3
    assert "　　…" in text
