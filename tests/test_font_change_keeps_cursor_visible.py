"""フォントを変えたあと、カーソル（打てる所）が画面に見えていること（引き継ぎ ⑲ の 3）.

Qt は文字の大きさを変えても「画面のいちばん上の行」を保つので、画面の
下の方にカーソルがあると、拡大したぶん画面の外へ押し出されていた
（そのまま打つと、見えていない所に文字が入る）。折り返しの切り替え
（``tests/test_wrap_switch_keeps_cursor_visible.py``）と同じく、フォントを
変えたらカーソルの所まで送る。同じフォントをもう一度設定しただけなら
読んでいる所から動かさない。

**見た目で結果が変わる条件はテストの中で固定する**（2026-11-27 の申し送り）:
フォントのファミリーと大きさはテストで明示し、横スクロールバーの太さも
スタイルシートで決めておく（テーマ次第で太さが変わり、1 回目の送りが
スクロールバーの出る前の大きさで計算されて行が隠れる形を、どの環境でも
同じ条件で確かめるため）。
"""

from __future__ import annotations

import pytest
from PySide6.QtWidgets import QApplication

from editor_app.editor import DEFAULT_FONT_FAMILY, WRAP_NONE, WRAP_WINDOW, EditorWidget
from editor_app.main_window import MainWindow

#: 行ごとに少し長さの違う本文。折り返さないモードではフォントを大きく
#: すると横スクロールバーが出る程度の長さにしてある。
TEXT = "\n".join(f"line {i} " + "y" * 60 for i in range(400))

SMALL = 9
LARGE = 30
THICK_SCROLLBAR = 40


@pytest.fixture
def fixed_look(qapp):
    """横スクロールバーの太さをテストの中で固定する（テーマに左右されない）。"""
    style = qapp.styleSheet()
    qapp.setStyleSheet(style + f"\nQScrollBar:horizontal {{ height: {THICK_SCROLLBAR}px; }}\n")
    yield
    qapp.setStyleSheet(style)


def _cursor_visible(editor: EditorWidget) -> bool:
    return editor.viewport().rect().contains(editor.cursorRect().center())


def _prepare(window: MainWindow, mode: str) -> EditorWidget:
    """小さい文字で、画面のいちばん下あたりの行にカーソルを置いたタブを用意する。"""
    window.resize(800, 600)
    window.set_wrap_mode(mode)
    window.set_font_settings(DEFAULT_FONT_FAMILY, SMALL)
    editor = window.current_editor()
    editor.setPlainText(TEXT)
    QApplication.processEvents()
    # 画面の上端を 100 行目に合わせ、カーソルは画面のいちばん下の行へ置く。
    editor.verticalScrollBar().setValue(100)
    QApplication.processEvents()
    bottom = editor.cursorForPosition(editor.viewport().rect().bottomLeft())
    bottom.movePosition(bottom.MoveOperation.Up)
    bottom.movePosition(bottom.MoveOperation.Up)
    editor.setTextCursor(bottom)
    QApplication.processEvents()
    assert _cursor_visible(editor), "前提: カーソルは画面の下の方に見えている"
    return editor


@pytest.mark.usefixtures("fixed_look")
@pytest.mark.parametrize("mode", [WRAP_NONE, WRAP_WINDOW])
def test_enlarging_the_font_brings_the_cursor_into_view(
    window: MainWindow, mode: str
) -> None:
    editor = _prepare(window, mode)
    position = editor.textCursor().position()

    window.set_font_settings(DEFAULT_FONT_FAMILY, LARGE)
    QApplication.processEvents()

    assert editor.textCursor().position() == position
    assert _cursor_visible(editor)


@pytest.mark.usefixtures("fixed_look")
def test_changing_only_the_family_brings_the_cursor_into_view(window: MainWindow) -> None:
    """ファミリーだけ変えても送る（大きさが同じでも行の高さは変わりうる）。"""
    editor = _prepare(window, WRAP_NONE)
    # 送ったかどうかを見分けるため、表示だけをカーソルから離しておく。
    editor.verticalScrollBar().setValue(0)
    QApplication.processEvents()
    assert not _cursor_visible(editor)

    window.set_font_settings("Serif", SMALL)
    QApplication.processEvents()

    assert _cursor_visible(editor)


@pytest.mark.usefixtures("fixed_look")
def test_setting_the_same_font_again_keeps_the_view(window: MainWindow) -> None:
    """同じフォントをもう一度設定しただけなら、読んでいる所から動かさない。"""
    editor = _prepare(window, WRAP_NONE)
    editor.verticalScrollBar().setValue(0)
    QApplication.processEvents()
    assert not _cursor_visible(editor)

    window.set_font_settings(DEFAULT_FONT_FAMILY, SMALL)
    QApplication.processEvents()

    assert editor.verticalScrollBar().value() == 0


def test_the_second_pass_runs_after_layout_updates(
    window: MainWindow, monkeypatch: pytest.MonkeyPatch
) -> None:
    """表示の更新が終わってから**もう一度**送る（``set_wrap_mode`` と同じ二段構え）。

    スクロールバーの出入りが絡む見た目は環境で変わるので、ここでは送った
    回数そのものを数えて、2 回目が後から来ることを確かめる。
    """
    editor = window.current_editor()
    calls: list[str] = []
    monkeypatch.setattr(editor, "ensureCursorVisible", lambda: calls.append("now"))

    editor.set_font_settings(DEFAULT_FONT_FAMILY, LARGE)
    assert calls == ["now"]
    QApplication.processEvents()
    assert calls == ["now", "now"]
