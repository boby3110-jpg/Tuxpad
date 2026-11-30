"""同じウィンドウの中でタブを並べ替えたあとも、見えているタブへそのまま打てること.

引き継ぎ⑱ 3 晩目の監査で確かめた「問題なし」の動きを縛っておくテスト。
並べ替え（:meth:`editor_app.tab_widget.EditorTabWidget.moveTab`）は
ページをいったんスタックから**取り除いて**入れ直す。取り除く操作は
フォーカスを落としやすい形（閉じる・別ウィンドウへ移すで実際に抜けた）
なので、ドラッグで並べ替えた直後もフォーカスが本文に残ることを見る。
フォーカスは ``hasFocus()`` ではなく**そのウィンドウの ``focusWidget()``**
で見る（``tests/test_close_tab_focus.py`` と同じ方針）。
"""

from __future__ import annotations

from editor_app.main_window import MainWindow


def _three_tabs(window: MainWindow):
    first = window.current_editor()
    second = window.new_file()
    third = window.new_file()
    return first, second, third


def test_dragging_the_shown_tab_keeps_the_focus_on_it(window: MainWindow) -> None:
    """表示中のタブをドラッグで左端へ動かしても、そのタブが見えていて打てる。"""
    _first, _second, third = _three_tabs(window)
    assert window.focusWidget() is third

    window.tabs.tabBar().tabMoveRequested.emit(2, 0)

    assert window.tabs.indexOf(third) == 0
    assert window.current_editor() is third
    assert window.focusWidget() is third


def test_dragging_another_tab_keeps_the_focus_where_it_was(window: MainWindow) -> None:
    """表示していないタブを並べ替えても、見えているタブも打てる所も変わらない。"""
    first, second, third = _three_tabs(window)
    window.tabs.setCurrentIndex(window.tabs.indexOf(second))
    second.setFocus()

    window.tabs.tabBar().tabMoveRequested.emit(window.tabs.indexOf(first), 2)

    assert window.tabs.indexOf(first) == 2
    assert window.current_editor() is second
    assert window.focusWidget() is second
    assert window.tabs.indexOf(third) == 1
