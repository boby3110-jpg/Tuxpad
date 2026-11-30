"""タブを閉じたあと、表示されているタブへフォーカスが移ること.

背景（2026-11-11、実機フィードバック）
--------------------------------------
タブを閉じると表示は隣のタブへ切り替わるのに、**そのまま打っても何も
入らなかった**（本文をクリックし直すまで入力できない）。閉じたタブが
持っていたフォーカスが、どこにも引き継がれていなかったため。

新規タブ (``new_file``) やタブの切り替え (``Ctrl+Tab``) は、切り替えた先の
本文へフォーカスを渡している。閉じるときだけ抜けていたので揃えた。

確かめ方は ``hasFocus()`` ではなく**そのウィンドウの ``focusWidget()``**。
``hasFocus()`` は「OS が今どのウィンドウを前面にしているか」にも左右され、
ヘッドレスのテストでは当てにならない（``tests/test_same_file_guard.py`` と
同じ方針）。
"""

from __future__ import annotations

import pytest
from PySide6.QtWidgets import QMessageBox

from editor_app.main_window import MainWindow


def _three_tabs(window: MainWindow):
    """無題タブを 3 枚にして、(1 枚目, 2 枚目, 3 枚目) を返す。"""
    first = window.current_editor()
    second = window.new_file()
    third = window.new_file()
    assert window.tabs.count() == 3
    return first, second, third


def test_closing_the_current_tab_focuses_the_tab_now_shown(window: MainWindow) -> None:
    """Ctrl+W で今のタブを閉じたら、切り替わった先の本文へそのまま打てる。"""
    _three_tabs(window)

    assert window.close_current_tab() is True

    shown = window.current_editor()
    assert shown is not None
    assert window.focusWidget() is shown


def test_closing_by_the_close_button_focuses_the_tab_now_shown(window: MainWindow) -> None:
    """× で今のタブを閉じたとき（フォーカスはタブバーへ移っている）も同じ。"""
    _three_tabs(window)
    window.tabs.tabBar().setFocus()
    assert window.focusWidget() is window.tabs.tabBar()

    assert window.close_tab(window.tabs.currentIndex()) is True

    assert window.focusWidget() is window.current_editor()


def test_closing_another_tab_focuses_the_tab_still_shown(window: MainWindow) -> None:
    """表示していないタブを × で閉じても、いま見えているタブへ打てる。

    見えているタブは変わらない。フォーカスだけがタブバーから本文へ戻る。
    """
    first, _second, third = _three_tabs(window)
    assert window.current_editor() is third
    window.tabs.tabBar().setFocus()

    assert window.close_tab(window.tabs.indexOf(first)) is True

    assert window.current_editor() is third
    assert window.focusWidget() is third


def test_a_cancelled_close_leaves_the_focus_alone(
    window: MainWindow, monkeypatch: pytest.MonkeyPatch
) -> None:
    """閉じるのをやめたら（未保存の確認でキャンセル）、フォーカスも動かさない。"""
    _first, _second, third = _three_tabs(window)
    third.setPlainText("未保存の変更")
    third.document().setModified(True)
    window.tabs.tabBar().setFocus()
    monkeypatch.setattr(
        "editor_app.main_window.show_message_box",
        lambda *args, **kwargs: QMessageBox.StandardButton.Cancel,
    )

    assert window.close_current_tab() is False

    assert window.tabs.count() == 3
    assert window.focusWidget() is window.tabs.tabBar()
    third.document().setModified(False)


def test_closing_the_last_tab_closes_the_window_without_error(window: MainWindow) -> None:
    """最後の 1 枚を閉じたらウィンドウごと閉じる（渡す先が無くても落ちない）。"""
    assert window.tabs.count() == 1

    assert window.close_current_tab() is True

    assert window.tabs.count() == 0
    assert window.isHidden()
