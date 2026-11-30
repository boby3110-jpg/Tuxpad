"""「置換」で 1 件ずつ進めたときの「次の対象」（引き継ぎ ⑲ の 1）.

以前は、置換すると検索し直した拍子に「今どれを指しているか」が捨てられ、
次の対象が全タブの**いちばん最初**のマッチへ戻っていた。続けて「置換」を
押すと、**飛ばしたはずの見えていない 1 件が、表示も切り替わらないまま
置換された**。Enter で選ばずにいきなり「置換」を押したときも、最初の
マッチが表示を切り替えずに置換されていた。

直したあと（利用者が提案どおりと回答）:

- 1 件置換したら、**置換した所の次の**マッチを指し、表示もそこへ移す。
  最後の 1 件のあとは先頭へ回る。マッチが無くなったら何も指さない。
- いきなり「置換」を押したら、まず 1 件目へ移って見せるだけ。
"""

from __future__ import annotations

import pytest

from editor_app.main_window import MainWindow
from editor_app.search_panel import SearchMatch
from editor_app.search_replace import _next_match_index


def make_tabs(window: MainWindow, *texts: str):
    editors = []
    for text in texts:
        window.new_file()
        editor = window.current_editor()
        editor.selectAll()
        editor.insertPlainText(text)
        editors.append(editor)
    return editors


def open_replace(window: MainWindow, query: str, replacement: str) -> None:
    window.show_replace_panel()
    window.search_panel._input.setPlainText(query)
    window.search_panel._replace_input.setPlainText(replacement)
    window.search_panel.run_search()


def selected(window: MainWindow) -> str:
    return window.current_editor().textCursor().selectedText()


def count_label(window: MainWindow) -> str:
    return window.search_panel._count_label.text()


# ----------------------------------------------------------------------
# 利用者の報告どおりの手順
# ----------------------------------------------------------------------
def test_replacing_goes_to_the_next_match_not_back_to_the_first(
    window: MainWindow,
) -> None:
    """A（1 枚目）・B・C・D（2 枚目）で A→B→C と進み、C だけ置換する。

    次の対象は D で、表示も D。もう一度押すと D が置換され、先頭の A へ
    回って**見せる**。A と B は残っている。
    """
    first, second = make_tabs(window, "A:テスト", "B:テスト C:テスト D:テスト")
    open_replace(window, "テスト", "済")
    for _ in range(3):  # Enter × 3 → C
        window.search_panel._go_to_next_match()
    assert count_label(window) == "3/4 件"

    window._replace_current_match()

    assert second.toPlainText() == "B:テスト C:済 D:テスト"
    assert window.tabs.currentWidget() is second
    assert window.search_panel.current_match().position == len("B:テスト C:済 D:")
    assert selected(window) == "テスト"
    assert count_label(window) == "3/3 件"

    window._replace_current_match()  # D を置換 → 先頭（A）へ回る

    assert second.toPlainText() == "B:テスト C:済 D:済"
    assert first.toPlainText() == "A:テスト"
    assert window.tabs.currentWidget() is first
    assert selected(window) == "テスト"
    assert count_label(window) == "1/2 件"


def test_pressing_replace_without_choosing_only_shows_the_first_match(
    window: MainWindow,
) -> None:
    """Enter で選ばずにいきなり「置換」→ 置換せず、1 件目（別のタブ）を見せる。"""
    first, second = make_tabs(window, "x テスト", "y テスト")
    open_replace(window, "テスト", "済")
    assert window.tabs.currentWidget() is second

    window._replace_current_match()

    assert first.toPlainText() == "x テスト"
    assert second.toPlainText() == "y テスト"
    assert window.tabs.currentWidget() is first
    assert selected(window) == "テスト"
    assert count_label(window) == "1/2 件"

    window._replace_current_match()  # 見えている 1 件目を置換 → 次（2 枚目）へ

    assert first.toPlainText() == "x 済"
    assert second.toPlainText() == "y テスト"
    assert window.tabs.currentWidget() is second
    assert count_label(window) == "1/1 件"


def test_the_last_replacement_leaves_nothing_pointed(window: MainWindow) -> None:
    (editor,) = make_tabs(window, "テスト")
    open_replace(window, "テスト", "済")
    window.search_panel._go_to_next_match()

    window._replace_current_match()

    assert editor.toPlainText() == "済"
    assert window.search_panel.current_match() is None
    assert not window.search_panel.has_current_match()
    assert count_label(window) == "見つかりません"


# ----------------------------------------------------------------------
# 「次の」の数え方
# ----------------------------------------------------------------------
def test_a_replacement_containing_the_query_is_skipped(window: MainWindow) -> None:
    """置換後の文字列に検索語が入っていても、その中ではなく後ろの 1 件へ進む。"""
    (editor,) = make_tabs(window, "a-a-a")
    open_replace(window, "a", "aa")
    window.search_panel._go_to_next_match()

    window._replace_current_match()

    assert editor.toPlainText() == "aa-a-a"
    assert window.search_panel.current_match().position == 3
    window._replace_current_match()
    assert editor.toPlainText() == "aa-aa-a"
    assert window.search_panel.current_match().position == 6


@pytest.mark.parametrize("replacement", ["", "とても長い置換後の文字列", "😀😀"])
def test_the_next_match_is_right_even_if_the_length_changes(
    window: MainWindow, replacement: str
) -> None:
    """短く・長く・BMP 外の文字（Qt では 2 単位）にしても、次の 1 件を正しく指す。"""
    (editor,) = make_tabs(window, "テスト・テスト・テスト")
    open_replace(window, "テスト", replacement)
    window.search_panel._go_to_next_match()

    window._replace_current_match()

    assert editor.toPlainText() == f"{replacement}・テスト・テスト"
    assert selected(window) == "テスト"
    assert count_label(window) == "1/2 件"
    cursor = editor.textCursor()
    assert cursor.selectionStart() == len(f"{replacement}・".encode("utf-16-le")) // 2


def test_a_replacement_with_characters_outside_bmp_and_the_query(
    window: MainWindow,
) -> None:
    """置換後の長さは Qt の数え方（UTF-16）で測る。

    「😀a」は Python では 2 文字、Qt では 3 単位。Python の文字数で
    数えると、置換後の文字列の中の「a」を次の 1 件とみなしてしまう。
    """
    (editor,) = make_tabs(window, "a-a")
    open_replace(window, "a", "😀a")
    window.search_panel._go_to_next_match()

    window._replace_current_match()

    assert editor.toPlainText() == "😀a-a"
    assert window.search_panel.current_match().position == 4
    assert count_label(window) == "2/2 件"


def test_stale_results_are_refreshed_before_showing_the_first_match(
    window: MainWindow,
) -> None:
    """検索し直す前の古い結果でも、見せる 1 件目は今の本文の検索語を指す。"""
    (editor,) = make_tabs(window, "あいう テスト")
    open_replace(window, "テスト", "済")
    window._auto_refresh_on_edit = False  # 本文の編集に追随しない（重い検索）
    cursor = editor.textCursor()
    cursor.setPosition(0)
    editor.setTextCursor(cursor)
    editor.insertPlainText("前に足した文字")

    window._replace_current_match()

    assert editor.toPlainText() == "前に足した文字あいう テスト"
    assert selected(window) == "テスト"


# ----------------------------------------------------------------------
# _next_match_index（直接）
# ----------------------------------------------------------------------
def _m(editor_index: int, position: int) -> SearchMatch:
    return SearchMatch(
        editor_index=editor_index, tab_title="t", position=position, length=1, line=1, snippet=""
    )


MATCHES = [_m(0, 2), _m(1, 0), _m(1, 5), _m(3, 1)]


@pytest.mark.parametrize(
    ("editor_index", "position", "expected"),
    [
        (0, 0, 0),  # 同じタブの後ろ
        (0, 3, 1),  # 同じタブに無ければ次のタブ
        (1, 1, 2),
        (1, 5, 2),  # 置換した所のすぐ後ろから始まるマッチも「次」
        (2, 0, 3),  # 間のタブにマッチが無くても飛ばす
        (3, 2, 0),  # 最後のあとは先頭へ回る
    ],
)
def test_next_match_index(editor_index: int, position: int, expected: int) -> None:
    assert _next_match_index(MATCHES, editor_index, position) == expected


def test_next_match_index_without_matches_is_none() -> None:
    assert _next_match_index([], 0, 0) is None
