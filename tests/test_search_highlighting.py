"""検索・置換でヒットした箇所を本文中にハイライトする機能のテスト。

実機フィードバックで追加。``QTextEdit.ExtraSelection`` を使うので本文自体は
変わらない。ハイライトの色までは検証せず、「対象範囲が正しく選ばれているか」
「現在指している箇所とそれ以外が分けられているか」を中心に確認する。
"""

from __future__ import annotations

from editor_app.main_window import MainWindow


def edit_text(editor, text: str) -> None:
    editor.selectAll()
    editor.insertPlainText(text)


def make_tabs(window: MainWindow, *texts: str) -> None:
    for text in texts:
        window.new_file()
        edit_text(window.current_editor(), text)
def set_query(window: MainWindow, query: str) -> None:
    """検索欄に検索語を入れて、実際に検索する。

    検索はインクリメンタルサーチではないので、入力しただけでは検索されない
    （Enter か「検索」ボタンに相当する明示的な実行が必要）。テストでは
    ``run_search()`` を直接呼んで、その「明示的な実行」だけを行う
    （Enter と違ってマッチへのジャンプはしない）。
    """
    window.search_panel._input.setPlainText(query)
    window.search_panel.run_search()


def test_search_highlights_all_matches_in_current_tab(window: MainWindow) -> None:
    make_tabs(window, "aXaXa\n")
    window.show_search_panel()
    set_query(window, "a")

    editor = window.current_editor()
    selections = editor.extraSelections()

    assert len(selections) == 3
    positions = sorted(sel.cursor.selectionStart() for sel in selections)
    assert positions == [0, 2, 4]


def test_search_highlights_span_across_tabs(window: MainWindow) -> None:
    make_tabs(window, "foo\n", "foo again\n")
    window.show_search_panel()
    set_query(window, "foo")

    editors = window.editors()
    assert len(editors[1].extraSelections()) == 1
    assert len(editors[2].extraSelections()) == 1


def test_the_current_match_is_marked_only_in_its_own_tab(
    window: MainWindow, qtbot
) -> None:
    """「現在指している 1 件」の色は、そのタブの中だけに出る。

    ハイライトはタブごとに ``set_match_highlights()`` を呼んで張り直す。
    「現在」の 1 件を渡す条件から**タブ番号の照合**が落ちると、
    その文字位置が**全部のタブで**「現在」の色に塗られる（検索語が
    どのタブにもある仕事のファイルでは、どれが今の 1 件なのか見分けが
    付かなくなる。さらに、そのタブの通常ハイライトからは 1 件抜ける）。
    """
    from PySide6.QtCore import Qt

    make_tabs(window, "aXaXa\n", "aaa\n")
    window.show_search_panel()
    set_query(window, "a")

    qtbot.keyClick(window.search_panel._input, Qt.Key.Key_Return)  # 1 件目へ

    current = window.search_panel.current_match()
    editors = window.editors()
    # 1 件目は 2 枚目のタブ（1 枚目は起動時の空タブ）の先頭にある。
    assert (current.editor_index, current.position) == (1, 0)

    own = editors[1].extraSelections()
    current_color = next(
        sel.format.background().color().name()
        for sel in own
        if sel.cursor.selectionStart() == current.position
    )
    # 前提: そのタブでは「現在」と「それ以外」が別の色で塗られている。
    assert len({sel.format.background().color().name() for sel in own}) == 2

    other = editors[2].extraSelections()
    # 3 件とも「それ以外」の色のまま（1 件も「現在」の色に化けない）。
    assert len(other) == 3
    colors = {sel.format.background().color().name() for sel in other}
    assert len(colors) == 1
    assert current_color not in colors


def test_navigating_marks_current_match_distinctly(window: MainWindow, qtbot) -> None:
    from PySide6.QtCore import Qt

    make_tabs(window, "aXaXa\n")
    window.show_search_panel()
    set_query(window, "a")

    qtbot.keyClick(window.search_panel._input, Qt.Key.Key_Return)  # 1件目へ

    editor = window.current_editor()
    selections = editor.extraSelections()
    current_formats = {sel.format.background().color().name() for sel in selections}
    # 「現在」と「それ以外」で異なる背景色が使われている（2色以上ある）こと。
    assert len(current_formats) == 2


def test_close_search_panel_clears_highlights(window: MainWindow) -> None:
    make_tabs(window, "foo foo\n")
    window.show_search_panel()
    set_query(window, "foo")
    assert window.current_editor().extraSelections()

    window.close_search_panel()

    assert window.current_editor().extraSelections() == []


def test_empty_query_clears_highlights(window: MainWindow) -> None:
    make_tabs(window, "foo foo\n")
    window.show_search_panel()
    set_query(window, "foo")
    assert window.current_editor().extraSelections()

    set_query(window, "")

    assert window.current_editor().extraSelections() == []


def test_replace_all_highlights_the_replacement_text(window: MainWindow) -> None:
    """全置換の後は、検索語ではなく置換後の文字列がハイライトされる。"""
    make_tabs(window, "foo bar foo\n")
    window.show_replace_panel()
    set_query(window, "foo")
    window.search_panel._replace_input.setPlainText("BAZ")

    window._replace_all_matches()

    editor = window.current_editor()
    selections = editor.extraSelections()
    assert len(selections) == 2
    texts = {editor.toPlainText()[s.cursor.selectionStart():s.cursor.selectionEnd()] for s in selections}
    assert texts == {"BAZ"}
