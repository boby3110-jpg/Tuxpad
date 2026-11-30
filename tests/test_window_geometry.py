"""ウィンドウ位置・サイズの永続化のテスト（実機フィードバックにより追加）。"""

from __future__ import annotations

import pytest
from PySide6.QtCore import QByteArray

from editor_app.main_window import (
    DEFAULT_WINDOW_SIZE,
    MIN_RESTORED_WINDOW_SIZE,
    MainWindow,
)
from editor_app.settings import load_window_geometry, save_window_geometry


def _size(window: MainWindow) -> tuple[int, int]:
    return (window.size().width(), window.size().height())


def test_default_size_is_520_by_600() -> None:
    """既定の大きさは横 520×縦 600（利用者の依頼、引き継ぎ⑳）。

    定数を書き換えると、下の「既定の大きさで開く」テストは定数と一緒に
    動いてしまうので、数字そのものをここで固定する。
    """
    assert DEFAULT_WINDOW_SIZE == (520, 600)


def test_no_saved_geometry_uses_default_size(window: MainWindow) -> None:
    assert load_window_geometry() is None
    assert _size(window) == (520, 600)


def test_broken_saved_geometry_uses_default_size(make_window) -> None:
    """保存した値を戻せなかった（``restoreGeometry`` が False）ときも既定の
    大きさで開くこと（引き継ぎ⑳）。

    戻り値を見ないと QMainWindow の素の大きさ（とても小さい）のまま開く。
    """
    broken = QByteArray(b"\x01\xd9\xd0\xcb not a geometry at all")
    save_window_geometry(broken)
    assert load_window_geometry() is not None
    assert not MainWindow().restoreGeometry(broken)

    restored = make_window()

    assert _size(restored) == DEFAULT_WINDOW_SIZE


def _saved_geometry_of_size(make_window, width: int, height: int) -> None:
    """その大きさの窓を閉じて、正しい形式の位置情報を保存させる。"""
    first = make_window()
    first.setMinimumSize(1, 1)
    first.resize(width, height)
    assert _size(first) == (width, height)
    first.close()


@pytest.mark.parametrize(
    ("width", "height"),
    [
        (120, 90),
        (MIN_RESTORED_WINDOW_SIZE - 1, 600),
        (520, MIN_RESTORED_WINDOW_SIZE - 1),
    ],
)
def test_tiny_restored_geometry_uses_default_size(
    make_window, width: int, height: int
) -> None:
    """戻せても幅か高さが極端に小さいときは既定の大きさで開くこと（⑳）。"""
    _saved_geometry_of_size(make_window, width, height)

    restored = make_window()

    assert _size(restored) == DEFAULT_WINDOW_SIZE


def test_restored_geometry_at_lower_bound_is_kept(make_window) -> None:
    """下限ちょうどの大きさは「普通に戻せた」ものとして尊重すること。"""
    _saved_geometry_of_size(
        make_window, MIN_RESTORED_WINDOW_SIZE, MIN_RESTORED_WINDOW_SIZE
    )

    restored = make_window()

    assert _size(restored) == (MIN_RESTORED_WINDOW_SIZE, MIN_RESTORED_WINDOW_SIZE)


def test_normal_restored_geometry_is_kept(make_window) -> None:
    """利用者が普段使う幅 520 前後の大きさは、そのまま戻ること（⑳）。"""
    _saved_geometry_of_size(make_window, 530, 640)

    restored = make_window()

    assert _size(restored) == (530, 640)


def test_close_event_saves_geometry(window: MainWindow) -> None:
    window.resize(640, 480)
    window.move(50, 60)

    window.close()

    saved = load_window_geometry()
    assert saved is not None


def test_saved_geometry_is_restored_in_new_window(
    window: MainWindow, make_window
) -> None:
    window.resize(640, 480)
    window.close()

    restored = make_window()

    assert restored.size().width() == 640
    assert restored.size().height() == 480


def test_empty_saved_geometry_is_treated_as_absent() -> None:
    """空の位置情報が保存されていたら「無い」ものとして扱うこと。

    ``load_window_geometry`` の約束は「保存されていなければ None」で、
    呼び出し側 (``MainWindow.__init__``) はその約束に乗って
    ``is not None`` だけを見ている。空の ``QByteArray`` をそのまま
    返すと、その約束が破れる（``restoreGeometry`` は空を渡されても
    何もせず False を返すので**画面上の見え方は今のところ変わらない**が、
    「値があるなら復元できる」という前提が崩れる）。
    """
    from PySide6.QtCore import QByteArray

    from editor_app.settings import save_window_geometry

    save_window_geometry(QByteArray())

    assert load_window_geometry() is None
