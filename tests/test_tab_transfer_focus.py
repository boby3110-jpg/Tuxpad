"""タブを別ウィンドウへ移した・切り離したあとのフォーカス（引き継ぎ ⑱ の監査）.

背景
----
2026-11-11、タブを閉じたあとフォーカスがどこにも無くなり、そのまま打っても
入らない抜けが実機で見つかった（``tests/test_close_tab_focus.py``）。
引き継ぎ ⑱ の監査で「タブが出ていく」似た操作を同じ目で見たところ、
**別ウィンドウへの移動**と**新しいウィンドウへの切り離し**（ダブルクリック・
右クリックメニュー・ドラッグ）にも同じ抜けがあった。

- 送り出した側: 出ていったタブがフォーカスを持ったまま去るので、
  残ったウィンドウの ``focusWidget()`` が ``None`` になっていた。
  戻ってきて打っても入らない。
- 切り離した先の新しいウィンドウ: 移したタブにフォーカスが無かった。

確かめ方は ``hasFocus()`` ではなく**そのウィンドウの ``focusWidget()``**
（``tests/test_close_tab_focus.py`` と同じ方針）。
"""

from __future__ import annotations

from PySide6.QtCore import QPoint

from editor_app.main_window import MainWindow
from editor_app.tab_bar import MultiRowTabBar


def _three_tabs(window: MainWindow):
    window.new_file()
    window.new_file()
    assert window.tabs.count() == 3
    assert window.focusWidget() is window.current_editor()
    return window.current_editor()


def _other_window(window: MainWindow) -> MainWindow:
    others = [w for w in window.open_windows() if w is not window]
    assert len(others) == 1
    return others[0]


def test_moving_a_tab_keeps_focus_in_the_source_window(make_window) -> None:
    """右クリックの「別のウィンドウへ移動」のあと、元のウィンドウに残って
    見えているタブへそのまま打てる。"""
    source = make_window()
    target = make_window()
    moving = _three_tabs(source)

    source._move_tab_via_menu(moving, target)

    assert source.tabs.count() == 2
    assert source.focusWidget() is source.current_editor()


def test_moving_a_tab_focuses_it_in_the_target_window(make_window) -> None:
    """移した先では、移したタブへそのまま打てる。

    移す先のウィンドウにフォーカスが無い状態から始める（今あるタブが
    フォーカスを持っていると、表示の切り替えに伴って Qt が偶然
    次のウィジェットへ回すことがあり、渡す行が無くても通ってしまう）。
    """
    source = make_window()
    target = make_window()
    moving = _three_tabs(source)
    target.current_editor().clearFocus()
    assert target.focusWidget() is None

    source._move_tab_via_menu(moving, target)

    assert target.current_editor() is moving
    assert target.focusWidget() is moving


def test_dropping_a_dragged_tab_keeps_focus_in_both_windows(make_window) -> None:
    """ドラッグで別ウィンドウへ落としたときも同じ（同じ処理を通る）。"""
    source = make_window()
    target = make_window()
    moving = _three_tabs(source)
    target.current_editor().clearFocus()
    MultiRowTabBar.set_drag_source(source.tabs.tabBar(), source.tabs.indexOf(moving))

    assert target.accept_dropped_tab() is True

    assert target.focusWidget() is moving
    assert source.focusWidget() is source.current_editor()


def test_tearing_off_by_menu_keeps_focus_in_the_source_window(window: MainWindow) -> None:
    """「新しいウィンドウへ分離」のあと、元のウィンドウに残ったタブへ打てる。"""
    leaving = _three_tabs(window)

    window._tear_off_via_menu(leaving)

    assert window.tabs.count() == 2
    assert window.focusWidget() is window.current_editor()


def test_tearing_off_by_double_click_keeps_focus_in_the_source_window(
    window: MainWindow,
) -> None:
    """タブのダブルクリックで切り離したときも同じ。"""
    leaving = _three_tabs(window)

    window._on_tab_double_clicked(window.tabs.indexOf(leaving))

    assert window.tabs.count() == 2
    assert window.focusWidget() is window.current_editor()


def test_torn_off_window_focuses_the_tab(window: MainWindow) -> None:
    """切り離してできた新しいウィンドウでは、そのタブへそのまま打てる。"""
    leaving = _three_tabs(window)

    new_window = window._tear_off_tab_to_new_window(leaving, QPoint(300, 300))

    assert new_window is not None
    assert new_window.current_editor() is leaving
    assert new_window.focusWidget() is leaving


def test_tearing_off_a_tab_that_is_not_shown_keeps_the_shown_tab_focused(
    window: MainWindow,
) -> None:
    """見えていないタブを切り離しても、見えているタブへ打てるまま。"""
    first = window.current_editor()
    shown = _three_tabs(window)

    window._tear_off_via_menu(first)

    assert window.current_editor() is shown
    assert window.focusWidget() is shown


def test_moving_the_last_tab_away_closes_the_source_window(make_window) -> None:
    """最後の 1 枚を移したら、元のウィンドウは今までどおり閉じる
    （フォーカスを戻す先が無くても落ちない）。"""
    source = make_window()
    target = make_window()
    only = source.current_editor()

    source._move_tab_via_menu(only, target)

    assert not source.isVisible()
    assert target.focusWidget() is only
