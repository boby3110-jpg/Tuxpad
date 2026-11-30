"""`EditorWidget` を作る口（コンストラクタ）が受け取るものを縛るテスト.

**なぜこのテストがあるか**（90〜94 回目の持ち越しの決着）

`EditorWidget.__init__` には長いあいだ `path` / `encoding` / `newline` の
3 つのキーワード引数があったが、**`src/` にもテストにも渡している所が
1 つも無かった**（渡しているのは `untitled_name` だけ）。90 回目に
「死んだキーワード引数」として見つかり、「消す」か「残して縛る」かの
判断が 4 回持ち越されていた。

94 回目に**消す**ことで決着させた理由は、単に使われていないからではなく、
**使うと後始末を迂回してしまう道だった**から:

- `path` のセッター (:attr:`EditorWidget.path`) は、指す先が変わったときに
  「上書き前の姿を既に控えた」印 (`_backed_up_path`) と「最後に見た
  ディスク上の見分け札」(`_disk_signature`) を捨て、`display_state_changed`
  を出す。
- `encoding` のセッターも、変わったときに `display_state_changed` を出す
  （ステータスバーの文字コード表示がこれで追いつく）。
- ところがコンストラクタは `self._path = ...` / `self._encoding = ...` と
  **裏の変数へ直に入れていた**ので、`path=` や `encoding=` を渡して作ると
  **この後始末がどれも走らない**。つまり「同じ状態を作る 2 つ目の道」が
  黙って別の振る舞いをする形で残っていた。

そこで引数ごと消し、**パスと文字コードを入れる道はセッターだけ**にした。
このテストは、誰かが同じ引数を復活させたとき（＝迂回路が戻ったとき）に
気づけるようにするためのもの。
"""

from __future__ import annotations

import inspect

import pytest

from editor_app.editor import DEFAULT_ENCODING, DEFAULT_NEWLINE, EditorWidget


def test_new_editor_starts_empty(qtbot):
    """作った直後のタブは「無題・UTF-8・LF」から始まる。"""
    editor = EditorWidget()
    qtbot.addWidget(editor)
    assert editor.path is None
    assert editor.encoding == DEFAULT_ENCODING
    assert editor.newline == DEFAULT_NEWLINE


@pytest.mark.parametrize("name", ["path", "encoding", "newline"])
def test_constructor_does_not_take_document_state(name):
    """コンストラクタは `path` / `encoding` / `newline` を受け取らない.

    受け取る形に戻すと、セッターの後始末（控えの印・見分け札の破棄・
    `display_state_changed`）を迂回する道ができてしまう。
    上のモジュールの説明を読むこと。
    """
    parameters = inspect.signature(EditorWidget.__init__).parameters
    assert name not in parameters, (
        f"`EditorWidget.__init__` に `{name}` が戻っている。"
        "パスと文字コードはセッター経由で入れること"
        "（コンストラクタは裏の変数へ直に入れるので後始末が走らない）。"
    )


@pytest.mark.parametrize("name", ["path", "encoding", "newline"])
def test_constructor_rejects_document_state(name):
    """実際に渡すと `TypeError` になる（見かけだけでなく本当に受け取らない）。"""
    with pytest.raises(TypeError):
        EditorWidget(**{name: None})


def test_untitled_name_is_still_accepted(qtbot):
    """`untitled_name` だけは残っている（`main_window` が渡している唯一のもの）。"""
    editor = EditorWidget(untitled_name="無題-7")
    qtbot.addWidget(editor)
    assert editor.display_name == "無題-7"
