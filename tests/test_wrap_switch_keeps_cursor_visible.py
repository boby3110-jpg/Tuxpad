"""折り返しを切り替えたあと、カーソル（打てる所）が画面に見えていること.

背景（引き継ぎ⑱ 3 晩目の監査）
------------------------------
「折り返さない」⇔「ウィンドウ幅で折り返す」の切り替えは、``QPlainTextEdit``
の ``setLineWrapMode`` が自分でカーソルの見える所までスクロールする。
ところが「指定文字数で折り返す」へ入る・そこから出る・文字数を変える
切り替えは、折り返しを自前の文書レイアウトが組むためそれが起きず、
行の高さが変わったぶん**カーソルが画面の外へ押し出されたまま**になって
いた（そのまま打つと、見えていない所に文字が入る）。

似た操作（Qt 側の 2 つのモードの切り替え）に揃えて、どの切り替えでも
カーソルが見える所まで送る。同じモード・同じ文字数をもう一度設定した
だけ（組み替えが起きない）ときは表示を動かさない。
"""

from __future__ import annotations

import pytest
from PySide6.QtWidgets import QApplication

from editor_app.editor import WRAP_FIXED, WRAP_NONE, WRAP_WINDOW, EditorWidget
from editor_app.main_window import MainWindow

#: 1 行がウィンドウ幅より十分長い本文（折り返すと行の高さが何倍にもなる）。
LONG_LINES = "\n".join(f"line {i} " + "x" * 150 for i in range(2000))

MODES = (WRAP_NONE, WRAP_WINDOW, WRAP_FIXED)


def _cursor_visible(editor: EditorWidget) -> bool:
    return editor.viewport().rect().contains(editor.cursorRect().center())


def _prepare(window: MainWindow, mode: str, *, scroll_away: bool) -> EditorWidget:
    """1000 行目にカーソルを置いた長い本文のタブを用意する。

    ``scroll_away`` なら、カーソルを置いたあと表示だけを上へずらして
    「カーソルから離れた所を読んでいる」状態にする。
    """
    window.resize(800, 600)
    window.set_wrap_mode(mode, column=40)
    editor = window.current_editor()
    editor.setPlainText(LONG_LINES)
    cursor = editor.textCursor()
    cursor.setPosition(editor.document().findBlockByNumber(1000).position() + 5)
    editor.setTextCursor(cursor)
    # 表示の更新（横スクロールバーが出る・消える）を済ませてから送る。
    # 先に送ると、スクロールバーが出る前の大きさで計算してカーソルの行が
    # 一番下で隠れ、前提の確認が赤くなる（テーマのスクロールバーが太いと
    # 起きる。全件実行でテーマのテストの後に流れたときに踏んだ）。
    QApplication.processEvents()
    editor.ensureCursorVisible()
    QApplication.processEvents()
    if scroll_away:
        bar = editor.verticalScrollBar()
        bar.setValue(bar.value() - 300)
        QApplication.processEvents()
        assert not _cursor_visible(editor)
    else:
        assert _cursor_visible(editor)
    return editor


@pytest.mark.parametrize("scroll_away", [False, True], ids=["cursor-shown", "scrolled-away"])
@pytest.mark.parametrize(
    ("before", "after"),
    [(b, a) for b in MODES for a in MODES if b != a],
)
def test_switching_wrap_mode_brings_the_cursor_into_view(
    window: MainWindow, before: str, after: str, scroll_away: bool
) -> None:
    """どの切り替えでも、終わったらカーソルが見えている（Qt の 2 モードと同じ）。"""
    editor = _prepare(window, before, scroll_away=scroll_away)
    position = editor.textCursor().position()

    window.set_wrap_mode(after, column=40)
    QApplication.processEvents()

    assert editor.textCursor().position() == position
    assert _cursor_visible(editor)


def test_changing_the_column_brings_the_cursor_into_view(window: MainWindow) -> None:
    """「指定文字数」のまま文字数だけ変えても、カーソルが見えている。"""
    editor = _prepare(window, WRAP_FIXED, scroll_away=False)

    window.set_wrap_mode(WRAP_FIXED, column=20)
    QApplication.processEvents()

    assert _cursor_visible(editor)


@pytest.mark.parametrize("mode", MODES)
def test_setting_the_same_wrap_again_keeps_the_view(window: MainWindow, mode: str) -> None:
    """組み替えが起きない（同じモード・同じ文字数）なら、読んでいる所から動かさない。"""
    editor = _prepare(window, mode, scroll_away=True)
    value = editor.verticalScrollBar().value()

    window.set_wrap_mode(mode, column=40)
    QApplication.processEvents()

    assert editor.verticalScrollBar().value() == value


def test_changing_only_the_unused_column_keeps_the_view(window: MainWindow) -> None:
    """文字数は「指定文字数」のときしか効かないので、他のモードで変えても動かさない。"""
    editor = _prepare(window, WRAP_WINDOW, scroll_away=True)
    value = editor.verticalScrollBar().value()

    window.set_wrap_mode(WRAP_WINDOW, column=20)
    QApplication.processEvents()

    assert editor.verticalScrollBar().value() == value


# ----------------------------------------------------------------------
# 横スクロールバーが太い見た目（2026-11-27）
#
# 折り返しをやめると横スクロールバーが新しく出て、表示領域が下から縮む。
# 切り替えた直後に 1 回だけカーソルの所へ送ると、スクロールバーが出る前の
# 大きさで計算してしまい、カーソルの行が**一番下でスクロールバーに半分
# 隠れた**まま止まった。利用者の実機（ダークテーマ）で起きる形で、全件の
# 中でテーマのテストの後に流れたときだけ赤くなって見つかった。
#
# **テーマそのものは当てない。** テーマの見た目（スクロールバーの太さ）は
# 環境変数やプラットフォームの設定で変わり、環境によっては細くなって
# 直す前でも通ってしまう（変異の道具の環境で実際にそうなった）。
# ここではスタイルシートで横スクロールバーを**確実に太く**して、
# どの環境でも同じ条件で確かめる。
# ----------------------------------------------------------------------
#: 横スクロールバーの高さ (px)。1 行の高さ（17px 前後）より十分太くする。
THICK_SCROLLBAR = 40


@pytest.fixture
def thick_horizontal_scrollbar(qapp):
    style = qapp.styleSheet()
    qapp.setStyleSheet(style + f"\nQScrollBar:horizontal {{ height: {THICK_SCROLLBAR}px; }}\n")
    yield
    qapp.setStyleSheet(style)


@pytest.mark.usefixtures("thick_horizontal_scrollbar")
@pytest.mark.parametrize("scroll_away", [False, True], ids=["cursor-shown", "scrolled-away"])
@pytest.mark.parametrize("before", [WRAP_WINDOW, WRAP_FIXED])
def test_unwrapping_keeps_the_cursor_above_a_new_horizontal_scrollbar(
    window: MainWindow, before: str, scroll_away: bool
) -> None:
    """折り返しをやめて横スクロールバーが出ても、カーソルの行が隠れない。"""
    editor = _prepare(window, before, scroll_away=scroll_away)

    window.set_wrap_mode(WRAP_NONE, column=40)
    QApplication.processEvents()

    bar = editor.horizontalScrollBar()
    assert bar.isVisible() and bar.height() >= THICK_SCROLLBAR, "前提: 太い横スクロールバーが出る"
    assert _cursor_visible(editor)
