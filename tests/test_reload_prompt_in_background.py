"""外部変更の確認（「再読み込みしますか？」）の出し方（引き継ぎ ⑲ の 2・4）.

4. 他のアプリで作業しているときに、Tuxpad で開いているファイルが外部で
   変わると、**Tuxpad が裏にいても確認がその場で前面に出て入力を奪った**
   （利用者の実機報告。「大惨事になりかけた」）。裏にいる間・最小化して
   いる間は確認を出さずに覚えておき、前面に出たときに出す。
2. 表示していないタブの話を訊くためにそのタブへ切り替えたまま、答えても
   戻らなかった。答えたら、確認の前に見ていたタブへ戻し、そこへ打てる
   ようにする（「すべて保存」と同じ扱い）。

``show_message_box`` は必ず差し替える（本物のモーダルが開くとヘッドレスで
固まる）。「前面にいるか」は offscreen ではあてにならないので、判定
(:meth:`_may_prompt_reload`) を**テストごとに**差し替えて作る。
"""

from __future__ import annotations

from pathlib import Path

import pytest
from PySide6.QtCore import QEvent
from PySide6.QtWidgets import QApplication, QMessageBox, QWidget

from editor_app.main_window import MainWindow

Yes = QMessageBox.StandardButton.Yes
No = QMessageBox.StandardButton.No


@pytest.fixture
def files(tmp_path: Path) -> tuple[Path, Path]:
    first = tmp_path / "first.txt"
    first.write_text("一枚目\n", encoding="utf-8")
    second = tmp_path / "second.txt"
    second.write_text("二枚目\n", encoding="utf-8")
    return first, second


class Prompts:
    """差し替えた確認ダイアログ。出たときに表示されていたタブも控える。"""

    def __init__(self, window: MainWindow, answer: QMessageBox.StandardButton) -> None:
        self.window = window
        self.answer = answer
        self.shown_tabs: list[QWidget] = []
        self.on_prompt = None

    def __call__(self, *_args, **_kwargs):
        self.shown_tabs.append(self.window.tabs.currentWidget())
        if self.on_prompt is not None:
            self.on_prompt()
        return self.answer


def patch_prompt(monkeypatch, window: MainWindow, answer) -> Prompts:
    prompts = Prompts(window, answer)
    monkeypatch.setattr("editor_app.file_watch.show_message_box", prompts)
    return prompts


def in_front(monkeypatch, window: MainWindow, value: bool) -> None:
    monkeypatch.setattr(window, "_may_prompt_reload", lambda: value)


def changed_outside(window: MainWindow, path: Path, text: str) -> None:
    """外部で書き換え、監視が気づいた状態にする。

    デバウンスのタイマーは止めておく（テストは :meth:`_process_pending_reloads`
    を直に呼んで「タイマーが発火した」ことにする。発火したあと、裏にいる
    間にタイマーを掛け直していないかを見られるように）。
    """
    path.write_text(text, encoding="utf-8")
    window._on_watched_file_changed(str(path.resolve()))
    assert window._reload_check_timer.isActive()
    window._reload_check_timer.stop()


# ----------------------------------------------------------------------
# 4. 裏にいる間は出さず、覚えておく
# ----------------------------------------------------------------------
def test_no_prompt_while_in_the_background(
    window: MainWindow, files, monkeypatch
) -> None:
    first, _second = files
    editor = window.open_path(first)
    prompts = patch_prompt(monkeypatch, window, Yes)
    in_front(monkeypatch, window, False)

    changed_outside(window, first, "外で書き換えた\n")
    window._process_pending_reloads()

    assert prompts.shown_tabs == []
    assert editor.toPlainText() == "一枚目\n"  # 再読み込みもしない
    assert str(editor.path) in window._pending_reload_paths  # 覚えている
    assert not window._reload_check_timer.isActive()  # 回し続けない


def test_prompt_once_when_the_window_comes_to_the_front(
    window: MainWindow, files, monkeypatch
) -> None:
    first, _second = files
    editor = window.open_path(first)
    prompts = patch_prompt(monkeypatch, window, Yes)
    in_front(monkeypatch, window, False)
    changed_outside(window, first, "外で書き換えた\n")
    window._process_pending_reloads()

    in_front(monkeypatch, window, True)
    window._resume_pending_reloads_if_allowed()
    assert window._reload_check_timer.isActive()  # いつものデバウンスを通す
    window._reload_check_timer.stop()
    window._process_pending_reloads()

    assert len(prompts.shown_tabs) == 1
    assert editor.toPlainText() == "外で書き換えた\n"
    assert window._pending_reload_paths == set()

    window._resume_pending_reloads_if_allowed()  # もう覚えているものは無い
    assert not window._reload_check_timer.isActive()


def test_coming_back_and_leaving_again_keeps_it_remembered(
    window: MainWindow, files, monkeypatch
) -> None:
    """前面に出てすぐ裏へ戻ったら（デバウンスの間に）、出さずに覚えたまま。"""
    first, _second = files
    editor = window.open_path(first)
    prompts = patch_prompt(monkeypatch, window, Yes)
    in_front(monkeypatch, window, True)
    changed_outside(window, first, "外で書き換えた\n")

    in_front(monkeypatch, window, False)
    window._process_pending_reloads()

    assert prompts.shown_tabs == []
    assert str(editor.path) in window._pending_reload_paths


def test_prompt_immediately_while_in_front(
    window: MainWindow, files, monkeypatch
) -> None:
    first, _second = files
    editor = window.open_path(first)
    prompts = patch_prompt(monkeypatch, window, Yes)
    in_front(monkeypatch, window, True)

    changed_outside(window, first, "外で書き換えた\n")
    window._process_pending_reloads()

    assert len(prompts.shown_tabs) == 1
    assert editor.toPlainText() == "外で書き換えた\n"


def test_a_tab_closed_while_remembered_is_not_asked_about(
    window: MainWindow, files, monkeypatch
) -> None:
    first, second = files
    editor = window.open_path(first)
    window.open_path(second)
    prompts = patch_prompt(monkeypatch, window, Yes)
    in_front(monkeypatch, window, False)
    changed_outside(window, first, "外で書き換えた\n")
    window._process_pending_reloads()

    window.close_editor(editor)
    in_front(monkeypatch, window, True)
    window._process_pending_reloads()

    assert prompts.shown_tabs == []


def test_activation_resumes_the_remembered_prompts(
    window: MainWindow, files, monkeypatch
) -> None:
    """``ActivationChange``（本体が前面に出た）で、覚えておいた確認を出しにいく。"""
    first, _second = files
    window.open_path(first)
    patch_prompt(monkeypatch, window, Yes)
    in_front(monkeypatch, window, False)
    changed_outside(window, first, "外で書き換えた\n")
    window._process_pending_reloads()

    in_front(monkeypatch, window, True)
    monkeypatch.setattr(window, "isActiveWindow", lambda: True)
    window.changeEvent(QEvent(QEvent.Type.ActivationChange))

    assert window._reload_check_timer.isActive()


def test_focus_moving_to_tuxpad_resumes_the_remembered_prompts(
    window: MainWindow, files, monkeypatch
) -> None:
    """アプリのフォーカスの移り（検索パネルへ戻ってきた場合など）でも出しにいく。"""
    first, _second = files
    window.open_path(first)
    patch_prompt(monkeypatch, window, Yes)
    in_front(monkeypatch, window, False)
    changed_outside(window, first, "外で書き換えた\n")
    window._process_pending_reloads()

    in_front(monkeypatch, window, True)
    QApplication.instance().focusWindowChanged.emit(None)

    assert window._reload_check_timer.isActive()


# ----------------------------------------------------------------------
# 4. 判定そのもの（_may_prompt_reload）
# ----------------------------------------------------------------------
def test_may_prompt_when_this_window_is_active(window: MainWindow, monkeypatch) -> None:
    monkeypatch.setattr(QApplication, "activeWindow", staticmethod(lambda: window))
    assert window._may_prompt_reload() is True


def test_may_prompt_when_its_search_panel_is_active(window: MainWindow, monkeypatch) -> None:
    """検索パネル（このウィンドウの別ウィンドウ）で打っている間は、前面扱い。"""
    window.show_search_panel()
    panel = window.search_panel
    monkeypatch.setattr(QApplication, "activeWindow", staticmethod(lambda: panel))
    assert window._may_prompt_reload() is True


def test_no_prompt_when_another_app_is_active(window: MainWindow, monkeypatch) -> None:
    monkeypatch.setattr(QApplication, "activeWindow", staticmethod(lambda: None))
    assert window._may_prompt_reload() is False


def test_no_prompt_when_another_tuxpad_window_is_active(make_window, monkeypatch) -> None:
    """ウィンドウが複数あるときは、それぞれが前面に出たときに自分のぶんを出す。"""
    mine = make_window()
    other = make_window()
    monkeypatch.setattr(QApplication, "activeWindow", staticmethod(lambda: other))
    assert mine._may_prompt_reload() is False
    assert other._may_prompt_reload() is True


def test_no_prompt_while_minimized(window: MainWindow, monkeypatch) -> None:
    monkeypatch.setattr(QApplication, "activeWindow", staticmethod(lambda: window))
    window.showMinimized()
    assert window._may_prompt_reload() is False


# ----------------------------------------------------------------------
# 2. 答えたら、確認の前に見ていたタブへ戻る
# ----------------------------------------------------------------------
@pytest.mark.parametrize("answer", [Yes, No], ids=["yes", "no"])
def test_answering_returns_to_the_tab_shown_before(
    window: MainWindow, files, monkeypatch, answer
) -> None:
    first, second = files
    changed = window.open_path(first)
    front = window.open_path(second)
    prompts = patch_prompt(monkeypatch, window, answer)
    in_front(monkeypatch, window, True)

    changed_outside(window, first, "外で書き換えた\n")
    window._process_pending_reloads()

    assert prompts.shown_tabs == [changed]  # 訊くときは変わったタブを見せる
    assert window.tabs.currentWidget() is front  # 答えたら元のタブへ
    assert window.focusWidget() is front  # そこへ打てる
    expected = "外で書き換えた\n" if answer == Yes else "一枚目\n"
    assert changed.toPlainText() == expected


def test_stays_when_the_changed_tab_was_already_shown(
    window: MainWindow, files, monkeypatch
) -> None:
    first, second = files
    window.open_path(second)
    changed = window.open_path(first)
    patch_prompt(monkeypatch, window, No)
    in_front(monkeypatch, window, True)

    changed_outside(window, first, "外で書き換えた\n")
    window._process_pending_reloads()

    assert window.tabs.currentWidget() is changed
    assert window.focusWidget() is changed


def test_does_not_go_back_to_a_tab_closed_meanwhile(
    window: MainWindow, files, monkeypatch
) -> None:
    first, second = files
    changed = window.open_path(first)
    front = window.open_path(second)
    prompts = patch_prompt(monkeypatch, window, No)
    prompts.on_prompt = lambda: window.close_editor(front)
    in_front(monkeypatch, window, True)

    changed_outside(window, first, "外で書き換えた\n")
    window._process_pending_reloads()

    assert window.tabs.indexOf(front) < 0
    assert window.tabs.currentWidget() is changed


def test_after_coming_to_the_front_returns_to_the_tab_shown_then(
    window: MainWindow, files, monkeypatch
) -> None:
    """4 と 2 がそろって成り立つ: 前面に出たときに訊き、答えたらそのとき見ていたタブへ。"""
    first, second = files
    changed = window.open_path(first)
    front = window.open_path(second)
    prompts = patch_prompt(monkeypatch, window, Yes)
    in_front(monkeypatch, window, False)
    changed_outside(window, first, "外で書き換えた\n")
    window._process_pending_reloads()
    assert prompts.shown_tabs == []

    in_front(monkeypatch, window, True)
    window._resume_pending_reloads_if_allowed()
    window._reload_check_timer.stop()
    window._process_pending_reloads()

    assert prompts.shown_tabs == [changed]
    assert window.tabs.currentWidget() is front
    assert changed.toPlainText() == "外で書き換えた\n"
