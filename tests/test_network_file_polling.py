"""ネットワーク/FUSE 上のファイルの外部変更を「自分から見に行く」仕組み（引き継ぎ ⑭）.

背景（実機で起きたこと、2026-10-12）
------------------------------------
NAS (CIFS) 上の Dropbox 同期フォルダのファイルを開いている最中に、**別の
マシンがそのファイルを書き換えても「再読み込みしますか？」が出なかった**。
原因は ``QFileSystemWatcher``（Linux では inotify）の原理的な限界で、
**カーネルがこのマシンで観測した変更しか拾えない**ためだった
（`file_watch.py` の作りの問題ではない）。

そこで ``file_watch.py`` に「ネットワーク/FUSE 上のファイルだけを、
:data:`~editor_app.file_watch.NETWORK_POLL_INTERVAL_MS` ごとに ``stat`` して
見に行く」道を足した。ここで見張るのは次の 2 つである。

1. **ちゃんと気づくか** — ネットワーク上のファイルが書き換わったら、
   既存の再読み込み確認の流れ（``_pending_reload_paths`` →
   ``_reload_check_timer`` → ``_maybe_reload_changed_file``）に
   **合流する**こと。新しい確認の道を作っていないこと。
2. **ローカルを巻き込まないか** — ここがいちばんの勘所。``stat`` を
   増やすと「タブが増えるほどファイルを開くのが遅くなる」という過去の
   不具合（`docs/performance-notes.md`、`tests/test_open_filesystem_cost.py`）を
   繰り返す。**ローカルのタブしか無いときは ``stat`` が 1 回も走らない**
   ことを、実際に ``os.stat`` を数えて確かめる。

ヘッドレスの CI に NAS は無いので、「このパスはネットワーク上」は
:meth:`~editor_app.file_watch.FileWatchMixin._is_network_path` を差し替えて
偽装する（**偽装できるようにメソッドへ切り出してある**）。判定そのもの
（``/proc/mounts`` の読み方）は、作ったマウント表を食わせて別に見る。

タイマーの発火そのもの（45 秒待つ）は試さず、:meth:`_poll_network_files` を
直接呼ぶ。待つテストは遅いうえに不安定で、見張りたいのは「発火したときに
何をするか」だからである（`tests/test_file_reload.py` と同じ方針）。
"""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path

import pytest
import shiboken6
from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QMessageBox

from editor_app import file_watch
from editor_app.fileio import file_signature
from editor_app.main_window import MainWindow


@pytest.fixture
def sample(tmp_path: Path) -> Path:
    path = tmp_path / "共有メモ.txt"
    path.write_text("最初の内容\n", encoding="utf-8")
    return path


def _poll_inline(work) -> None:
    """見回りを、別スレッドを立てずにその場で走らせる（テスト用）。"""
    work()


@pytest.fixture(autouse=True)
def poll_inline(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """このファイルのテストでは、既定で見回りを**その場で**走らせる。

    製品では ``stat`` は別スレッドで走る（引き継ぎ ⑮）。そのままだと
    「``_poll_network_files()`` を呼んだ直後に結果を見る」という、この
    ファイルのほとんどのテストの書き方が使えない——かといって全件を
    ``qtbot.waitUntil`` で書き換えると、見張りたいこと（気づくか・
    ローカルを巻き込まないか・断られたら黙るか）がスレッドの待ち合わせに
    埋もれてしまう。そこで**走らせる道だけ**を差し替える。

    **本物のスレッドを通すテストは ``@pytest.mark.real_poll_thread`` を
    付ける**こと（そちらだけはこの差し替えをしない）。
    「別スレッドを使わずその場で ``stat`` する」という壊し方は、その
    印を付けたテストが捕まえる（＝この差し替えで見張りが消えてはいない）。
    """
    if "real_poll_thread" in request.keywords:
        return
    monkeypatch.setattr(file_watch, "_poll_executor", _poll_inline)


def _pretend_network(monkeypatch: pytest.MonkeyPatch, *paths: Path) -> None:
    """渡したパスだけを「ネットワーク/FUSE 上」として扱わせる。"""
    wanted = {str(path) for path in paths}
    monkeypatch.setattr(
        MainWindow, "_is_network_path", lambda self, path: str(path) in wanted
    )


def _pretend_network_mount(monkeypatch: pytest.MonkeyPatch, directory: Path) -> None:
    """そのフォルダを「CIFS のマウント点」として扱わせる。

    :func:`_pretend_network` との違いが大事。あちらは
    :meth:`~editor_app.file_watch.FileWatchMixin._is_network_path` ごと
    差し替えてしまうので、**判定の中身は 1 行も通らない**（「どのパスも
    ネットワークと見ない」という変異が生き残る＝実機の不具合そのものを
    見逃す）。こちらは**マウント表だけ**を差し替えるので、
    ``/proc/mounts`` の読み方から確認ダイアログまで、本物の道が通る。
    """
    monkeypatch.setattr(
        file_watch,
        "_mount_table_cache",
        ((str(directory), True), ("/", False)),
    )


def _patch_prompt(
    monkeypatch: pytest.MonkeyPatch, answer: QMessageBox.StandardButton
) -> list[str]:
    """再読み込みの確認ダイアログを差し替え、出た本文を記録する。

    差し替え先は ``editor_app.file_watch``（中核がそこにあるため）。
    **ここを間違えると本物のモーダルダイアログが開き、応答する人のいない
    ヘッドレスのテストがそのまま固まる。**
    """
    messages: list[str] = []

    def fake(_parent, _icon, _title, message, *_args, **_kwargs):
        messages.append(message)
        return answer

    monkeypatch.setattr("editor_app.file_watch.show_message_box", fake)
    return messages


def _rewrite(path: Path, text: str) -> None:
    """外部のマシンが書き換えた、という状況を作る。

    中身の**長さも変える**ようにしている。見分け札は
    ``(更新日時 ns, サイズ)`` の対なので、長さが変わっていれば
    更新日時の分解能が粗い環境でも必ず違いが出る。
    """
    path.write_text(text, encoding="utf-8")


# ----------------------------------------------------------------------
# 1. ネットワーク上のファイルの変更に気づき、既存の流れへ合流する
# ----------------------------------------------------------------------
def test_poll_detects_change_and_joins_the_existing_reload_flow(
    window: MainWindow, sample: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ポーリングで気づいた変更が、既存の再読み込み確認からそのまま読み直される。"""
    editor = window.open_path(sample)
    _pretend_network(monkeypatch, sample)
    messages = _patch_prompt(monkeypatch, QMessageBox.StandardButton.Yes)

    _rewrite(sample, "別のマシンが書き換えた、もっと長い内容\n")
    window._poll_network_files()

    # 「自分で確認ダイアログを出す」のではなく、既存の入口に積むこと。
    assert str(sample) in window._pending_reload_paths
    assert window._reload_check_timer.isActive()
    assert messages == []  # まだ何も訊いていない（デバウンスの手前）

    window._process_pending_reloads()

    assert len(messages) == 1
    assert "外部で変更されました" in messages[0]
    assert editor.toPlainText() == "別のマシンが書き換えた、もっと長い内容\n"
    assert editor.is_modified is False


def test_poll_detects_a_change_through_the_real_mount_check(
    window: MainWindow, sample: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """**判定を偽装せず**、マウント表だけを差し替えて端から端まで通す。

    他の多くのテストは ``_is_network_path`` ごと差し替えて「見回りの
    振る舞い」を見ているが、それでは**判定そのものが黙っていても緑**に
    なる（「どのパスもネットワーク上と見ない」＝今回の不具合に戻る変異が
    生き残る）。ここだけは ``/proc/mounts`` の読み方からダイアログまで、
    本物の道を通す。
    """
    _pretend_network_mount(monkeypatch, sample.parent)
    editor = window.open_path(sample)
    messages = _patch_prompt(monkeypatch, QMessageBox.StandardButton.Yes)

    # 本物の判定で「ネットワーク上」と分かるので、見回りが始まっている。
    assert window._network_poll_timer.isActive() is True

    _rewrite(sample, "別のマシンが書き換えた、もっと長い内容\n")
    window._poll_network_files()
    window._process_pending_reloads()

    assert len(messages) == 1
    assert editor.toPlainText() == "別のマシンが書き換えた、もっと長い内容\n"


def test_local_file_is_left_alone_by_the_real_mount_check(
    window: MainWindow, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """**対照**: 同じ道で、ローカル扱いのフォルダは見回らない。

    上のテストと対にしてある。上だけだと「常にネットワークと見る」実装
    （＝遅いフォルダを無駄に stat する）でも緑になってしまう。
    """
    monkeypatch.setattr(file_watch, "_mount_table_cache", (("/", False),))
    path = tmp_path / "ローカル.txt"
    path.write_text("ローカルのファイル\n", encoding="utf-8")
    window.open_path(path)
    messages = _patch_prompt(monkeypatch, QMessageBox.StandardButton.Yes)

    assert window._network_poll_timer.isActive() is False

    _rewrite(path, "書き換わったが、inotify に任せる内容\n")
    window._poll_network_files()
    window._process_pending_reloads()

    assert messages == []


# ----------------------------------------------------------------------
# タイマーが実際に見回りへつながっているか
# ----------------------------------------------------------------------
def test_the_poll_timer_is_wired_to_the_check(
    window: MainWindow, sample: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """タイマーが発火したら、本当に見回りが走ること。

    45 秒待つ代わりに ``timeout`` を自分で出す。結線は 1 行きりなので、
    **外しても他のテストは全部緑のまま通る**（＝「45 秒ごとに何もしない」
    状態に黙って戻る）。
    """
    _pretend_network_mount(monkeypatch, sample.parent)
    window.open_path(sample)
    messages = _patch_prompt(monkeypatch, QMessageBox.StandardButton.Yes)

    _rewrite(sample, "タイマーの発火で気づくべき、もっと長い内容\n")
    window._network_poll_timer.timeout.emit()
    window._process_pending_reloads()

    assert len(messages) == 1


def test_the_poll_interval_is_between_30_and_60_seconds(window: MainWindow) -> None:
    """見回りの間隔が、利用者と決めた 30〜60 秒の範囲にあること。

    短すぎれば遅いフォルダを叩きすぎ、長すぎれば「気づかない」に近づく。
    定数で切り出してあるので、実機で重ければここを伸ばせる。
    """
    assert 30_000 <= file_watch.NETWORK_POLL_INTERVAL_MS <= 60_000
    assert window._network_poll_timer.interval() == file_watch.NETWORK_POLL_INTERVAL_MS
    # 繰り返し発火すること（単発だと 1 回見たら終わってしまう）。
    assert window._network_poll_timer.isSingleShot() is False


def test_poll_is_quiet_when_the_file_has_not_changed(
    window: MainWindow, sample: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """何も変わっていなければ、ポーリングは何もしない（毎分ダイアログを出さない）。"""
    window.open_path(sample)
    _pretend_network(monkeypatch, sample)
    messages = _patch_prompt(monkeypatch, QMessageBox.StandardButton.Yes)

    window._poll_network_files()
    window._poll_network_files()

    assert window._pending_reload_paths == set()
    assert window._reload_check_timer.isActive() is False
    assert messages == []


def test_poll_notices_a_change_made_while_the_editor_was_untouched(
    window: MainWindow, sample: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """同じ大きさでも、更新日時が動いていれば気づく（札は対で見ている）。"""
    window.open_path(sample)
    _pretend_network(monkeypatch, sample)
    _patch_prompt(monkeypatch, QMessageBox.StandardButton.No)

    # 中身の長さは変えず、更新日時だけを 10 秒先へ動かす。
    stat = sample.stat()
    os.utime(sample, ns=(stat.st_atime_ns, stat.st_mtime_ns + 10_000_000_000))
    window._poll_network_files()

    assert str(sample) in window._pending_reload_paths


# ----------------------------------------------------------------------
# 2. ローカルのタブしか無いときは stat が 1 回も走らない（性能の肝）
# ----------------------------------------------------------------------
class _StatCounter:
    """``os.stat`` / ``os.lstat`` の呼び出し回数を数える。

    数え方は `tests/test_open_filesystem_cost.py` と同じにしてある
    （あちらは「開くときに増えないこと」、ここは「ポーリングで 1 回も
    走らないこと」を見る）。
    """

    def __init__(self) -> None:
        self.count = 0

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        real_stat, real_lstat = os.stat, os.lstat

        def counted_stat(*args, **kwargs):
            self.count += 1
            return real_stat(*args, **kwargs)

        def counted_lstat(*args, **kwargs):
            self.count += 1
            return real_lstat(*args, **kwargs)

        monkeypatch.setattr(os, "stat", counted_stat)
        monkeypatch.setattr(os, "lstat", counted_lstat)


def test_local_only_tabs_are_never_stat_ed_by_polling(
    window: MainWindow, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ローカルのタブだけのときは、ポーリングが ``stat`` を 1 回も呼ばない。

    **この機能でいちばん壊してはいけないところ。** ローカルは inotify で
    足りているので、見に行くだけ無駄——しかも rclone/FUSE のような遅い
    ファイルシステムでは ``stat`` 1 回がそのまま体感の遅さになる。

    判定は**本物**（``/proc/mounts`` を読む
    :meth:`~editor_app.file_watch.FileWatchMixin._is_network_path`）を
    使う。偽装してしまうと、「本物の判定でローカルがローカルと分かるか」
    という肝心のところが見張れない。
    """
    for index in range(5):
        path = tmp_path / f"local{index}.txt"
        path.write_text(f"{index} 番目\n", encoding="utf-8")
        assert window.open_path(path) is not None

    counter = _StatCounter()
    with monkeypatch.context() as patch:
        counter.install(patch)
        window._poll_network_files()

    assert counter.count == 0
    assert window._pending_reload_paths == set()


def test_polling_timer_stays_off_while_only_local_files_are_open(
    window: MainWindow, tmp_path: Path
) -> None:
    """ローカルのタブだけなら、そもそもタイマーが動いていない。

    「対象が空ならタイマーごと止める」ことで、ローカルだけで使っている
    利用者にはこの機能による負荷が**まったく掛からない**ようにしてある。
    """
    path = tmp_path / "ローカル.txt"
    path.write_text("ローカルのファイル\n", encoding="utf-8")
    window.open_path(path)

    assert window._network_poll_timer.isActive() is False


def test_polling_timer_starts_and_stops_with_the_network_tab(
    window: MainWindow, sample: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ネットワーク上のタブを開けばタイマーが動き、閉じれば止まる。"""
    _pretend_network(monkeypatch, sample)
    local = tmp_path / "ローカル.txt"
    local.write_text("ローカル\n", encoding="utf-8")

    window.open_path(local)
    assert window._network_poll_timer.isActive() is False

    editor = window.open_path(sample)
    assert window._network_poll_timer.isActive() is True

    window.tabs.removeTab(window.tabs.indexOf(editor))
    window._refresh_file_watches()
    assert window._network_poll_timer.isActive() is False


# ----------------------------------------------------------------------
# 3. ウィンドウがアクティブになったときにも 1 回走る
# ----------------------------------------------------------------------
def test_activating_the_window_runs_one_check(
    window: MainWindow, sample: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """他のアプリから戻ってきた瞬間にも見に行く（45 秒待たせないため）。"""
    window.open_path(sample)
    _pretend_network(monkeypatch, sample)
    _patch_prompt(monkeypatch, QMessageBox.StandardButton.No)

    _rewrite(sample, "他のアプリで直してきた、もっと長い内容\n")
    window.activateWindow()
    assert window.isActiveWindow()
    window.changeEvent(QEvent(QEvent.Type.ActivationChange))

    assert str(sample) in window._pending_reload_paths


def test_other_change_events_do_not_run_a_check(
    window: MainWindow, sample: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """アクティブ化**以外**の ``changeEvent`` では見に行かない。

    ``changeEvent`` はテーマ変更・フォント変更・有効無効の切り替えなど
    さまざまな理由で飛んでくる。そのすべてで ``stat`` していては、
    「間隔を空けて見に行く」という設計が崩れる。
    """
    window.open_path(sample)
    _pretend_network(monkeypatch, sample)
    _rewrite(sample, "書き換わっているが、まだ気づかなくてよい内容\n")

    window.changeEvent(QEvent(QEvent.Type.StyleChange))
    window.changeEvent(QEvent(QEvent.Type.FontChange))

    assert window._pending_reload_paths == set()


# ----------------------------------------------------------------------
# 4. 閉じたウィンドウは、もう何も訊いてこない
# ----------------------------------------------------------------------
def test_closing_the_window_stops_the_polling_timer(
    window: MainWindow, sample: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """閉じたウィンドウが 45 秒後に「再読み込みしますか？」と言い出さない。

    デバウンスのタイマーで同じ踏み方を既にしている（閉じたはずの
    ウィンドウが後からダイアログを出す）。ポーリングのタイマーは
    **一度きりではなく何度でも**発火するので、止め忘れたときの壊れ方は
    そちらより悪い。
    """
    _pretend_network(monkeypatch, sample)
    window.open_path(sample)
    assert window._network_poll_timer.isActive() is True

    window.close()

    assert window._network_poll_timer.isActive() is False
    assert window._pending_reload_paths == set()
    assert window._declined_reload_signatures == {}


def test_polling_a_closed_window_does_not_ask(
    window: MainWindow, sample: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """閉じたあとに発火してしまっても、確認は出ない（取りこぼしへの保険）。"""
    _pretend_network(monkeypatch, sample)
    window.open_path(sample)
    messages = _patch_prompt(monkeypatch, QMessageBox.StandardButton.Yes)

    window.close()
    _rewrite(sample, "閉じた後に書き換わった、もっと長い内容\n")
    window._poll_network_files()
    window._process_pending_reloads()

    assert messages == []


def test_a_closed_window_does_not_even_stat(
    window: MainWindow, sample: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """閉じた窓では **``stat`` もしない**（入口で止める。結果の側で捨てない）。

    上のテストの対。確認が出ないことだけを見ていると、「入口の確認を
    外しても、結果を受け取る側が捨てるので誰も気づかない」状態になる
    （引き継ぎ ⑮ で確認が 2 か所になった）。**遅い共有フォルダへの
    ``stat`` と別スレッドは、閉じた窓のために使ってはいけない**ので、
    入口で止まっていること自体をここで縛る。
    """
    _pretend_network(monkeypatch, sample)
    window.open_path(sample)
    stat_ed: list[Path] = []
    real = file_watch.file_signature

    def counting_signature(path: Path):
        stat_ed.append(path)
        return real(path)

    monkeypatch.setattr(file_watch, "file_signature", counting_signature)

    window.close()
    window._poll_network_files()

    assert stat_ed == []


def test_minimized_window_still_polls(
    window: MainWindow, sample: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """**最小化しているだけ**のウィンドウでは、見張りを止めない。

    上の 2 件（閉じたら黙る）とこれは対になっている。「閉じた」の判定を
    ``isVisible()`` で書くと最小化まで巻き込み、**タスクバーに入れている
    あいだ外部変更に気づかない**——実機でいちばん起こりやすい形で
    不具合そのものに戻る。``isHidden()`` は最小化では ``False`` になる。

    気づいた変更は、**最小化している間は確認を出さずに覚えておき**、
    元に戻したときに出す（引き継ぎ ⑲ の 4。裏で確認が前面に出て入力を
    奪わないため）。
    """
    _pretend_network(monkeypatch, sample)
    editor = window.open_path(sample)
    assert editor is not None
    messages = _patch_prompt(monkeypatch, QMessageBox.StandardButton.Yes)

    window.showMinimized()
    assert window.isHidden() is False
    _rewrite(sample, "最小化中に書き換わった、もっと長い内容\n")
    window._poll_network_files()
    window._process_pending_reloads()

    assert messages == []
    assert str(editor.path) in window._pending_reload_paths

    window.showNormal()
    monkeypatch.setattr(window, "_may_prompt_reload", lambda: True)
    window._process_pending_reloads()

    assert len(messages) == 1


# ----------------------------------------------------------------------
# 5. 未保存の変更があるタブでも、既存の流れに乗る
# ----------------------------------------------------------------------
def test_modified_tab_goes_through_the_existing_confirmation(
    window: MainWindow, sample: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """未保存のタブでは、既存の「編集は破棄されます」の確認がそのまま出る。

    ポーリング用に新しい分岐を作っていないことの確認。断れば本文は
    そのままで、未保存マークも落ちない。
    """
    editor = window.open_path(sample)
    editor.setPlainText("編集中の内容\n")
    editor.set_modified(True)  # 未保存の編集がある状態にする
    assert editor.is_modified is True
    _pretend_network(monkeypatch, sample)
    messages = _patch_prompt(monkeypatch, QMessageBox.StandardButton.No)

    _rewrite(sample, "別のマシンが書き換えた、もっと長い内容\n")
    window._poll_network_files()
    window._process_pending_reloads()

    assert len(messages) == 1
    assert "未保存の変更があります" in messages[0]
    assert editor.toPlainText() == "編集中の内容\n"
    assert editor.is_modified is True


# ----------------------------------------------------------------------
# 断られた確認を、45 秒ごとに訊き直さない（ただし保存の見張りは緩めない）
# ----------------------------------------------------------------------
def test_declined_reload_is_not_asked_again_for_the_same_disk_state(
    window: MainWindow, sample: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """「いいえ」と答えたら、ディスクがそのままの間は訊き直さない。

    監視 (inotify) は「変わった瞬間」に 1 回来るので断れば終わりだが、
    ポーリングは「今のディスクが本文と違う」ことを根拠にするため、
    覚えておかないと **45 秒ごとに同じ確認を出し続ける**。
    """
    window.open_path(sample)
    _pretend_network(monkeypatch, sample)
    messages = _patch_prompt(monkeypatch, QMessageBox.StandardButton.No)

    _rewrite(sample, "別のマシンが書き換えた、もっと長い内容\n")
    window._poll_network_files()
    window._process_pending_reloads()
    assert len(messages) == 1

    window._poll_network_files()
    window._process_pending_reloads()
    assert len(messages) == 1  # 2 度目は訊かない


def test_declined_reload_asks_again_after_another_change(
    window: MainWindow, sample: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """一度断っても、**さらに書き換わったら**もう一度訊く。

    「断られた」を覚えるのは、あくまで**その状態のディスク**について。
    覚えたまま黙り続けると、不具合そのもの（外部変更に気づかない）に戻る。
    """
    window.open_path(sample)
    _pretend_network(monkeypatch, sample)
    messages = _patch_prompt(monkeypatch, QMessageBox.StandardButton.No)

    _rewrite(sample, "1 回目の書き換え\n")
    window._poll_network_files()
    window._process_pending_reloads()
    assert len(messages) == 1

    _rewrite(sample, "2 回目の書き換え。長さも変えてある\n")
    window._poll_network_files()
    window._process_pending_reloads()
    assert len(messages) == 2


def test_declining_a_reload_does_not_advance_the_disk_signature(
    window: MainWindow, sample: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """断っても、**保存直前のチェックは外部変更を見逃さない**。

    ここは安全にかかわる。「もう訊かない」を
    :meth:`~editor_app.editor.EditorWidget.remember_disk_state` で実現すると、
    その札は保存直前のチェック
    (:meth:`~editor_app.file_commands.FileCommandsMixin._check_external_change`)
    も見ているため、**断っただけの利用者が他のマシンの編集を黙って
    上書きしてしまう**。ポーリングを黙らせる札は、タブが知っている
    ディスクの札とは別に持たなければならない。
    """
    editor = window.open_path(sample)
    opened_signature = editor.disk_signature
    _pretend_network(monkeypatch, sample)
    _patch_prompt(monkeypatch, QMessageBox.StandardButton.No)

    _rewrite(sample, "別のマシンが書き換えた、もっと長い内容\n")
    window._poll_network_files()
    window._process_pending_reloads()

    # タブが知っているディスクの状態は、開いたときのまま（進んでいない）。
    assert editor.disk_signature == opened_signature
    assert editor.disk_signature != file_signature(sample)


def test_declined_state_is_forgotten_when_the_tab_closes(
    window: MainWindow, sample: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """タブを閉じれば「断られた」も忘れる（開き直したらまた訊いてよい）。"""
    editor = window.open_path(sample)
    _pretend_network(monkeypatch, sample)
    _patch_prompt(monkeypatch, QMessageBox.StandardButton.No)

    _rewrite(sample, "別のマシンが書き換えた、もっと長い内容\n")
    window._poll_network_files()
    window._process_pending_reloads()
    assert str(sample) in window._declined_reload_signatures

    window.tabs.removeTab(window.tabs.indexOf(editor))
    window._refresh_file_watches()

    assert window._declined_reload_signatures == {}


# ----------------------------------------------------------------------
# 長い処理の最中は見に行かない
# ----------------------------------------------------------------------
def test_polling_is_deferred_during_a_long_operation(
    window: MainWindow, sample: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """全置換のような長い処理の最中は、ポーリングも控える。

    途中で本文を丸ごと入れ替えると、置換の残りが別の本文に対して走る
    （引き継ぎ ⑨ でバッチ化したときに起こりうるようになった）。
    """
    window.open_path(sample)
    _pretend_network(monkeypatch, sample)
    _rewrite(sample, "処理中に書き換わった、もっと長い内容\n")

    window._long_operation_active = True
    try:
        window._poll_network_files()
        assert window._pending_reload_paths == set()
    finally:
        window._long_operation_active = False

    window._poll_network_files()
    assert str(sample) in window._pending_reload_paths


def test_polling_does_not_stat_during_a_long_operation(
    window: MainWindow, sample: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """長い処理の最中は ``stat`` もしない（止めるのは入口であること）。"""
    window.open_path(sample)
    _pretend_network(monkeypatch, sample)

    counter = _StatCounter()
    window._long_operation_active = True
    try:
        with monkeypatch.context() as patch:
            counter.install(patch)
            window._poll_network_files()
    finally:
        window._long_operation_active = False

    assert counter.count == 0


# ----------------------------------------------------------------------
# 無題タブはポーリングの対象にならない
# ----------------------------------------------------------------------
def test_untitled_tabs_are_not_polled(
    window: MainWindow, monkeypatch: pytest.MonkeyPatch
) -> None:
    """まだ保存していないタブは見に行かない（見に行く先が無い）。"""
    monkeypatch.setattr(MainWindow, "_is_network_path", lambda self, path: True)

    counter = _StatCounter()
    with monkeypatch.context() as patch:
        counter.install(patch)
        window._poll_network_files()

    assert counter.count == 0
    assert window._network_poll_timer.isActive() is False


# ----------------------------------------------------------------------
# マウント種別の判定（/proc/mounts の読み方）
# ----------------------------------------------------------------------
#: ``/proc/mounts`` の体裁をなぞった作りもの。利用者の実機に合わせて
#: ``/mnt/online`` を CIFS、``/mnt/gdrive`` を rclone (FUSE) にしてある。
FAKE_MOUNTS = """\
proc /proc proc rw,nosuid 0 0
/dev/sda2 / ext4 rw,relatime 0 0
/dev/sda1 /boot/efi vfat rw 0 0
systemd-1 /mnt/online autofs rw,relatime,fd=60,direct 0 0
//100.93.179.89/LAMP /mnt/online cifs rw,actimeo=5 0 0
rclone /mnt/gdrive fuse.rclone rw,nosuid,nodev 0 0
server:/export /srv/nfs nfs4 rw 0 0
/dev/sdb1 /mnt/online/local-disk ext4 rw 0 0
//nas/share /mnt/my\\040disk cifs rw 0 0
ntfs-3g /mnt/windows fuseblk rw 0 0
"""


@pytest.fixture
def mount_table(tmp_path: Path) -> tuple[tuple[str, bool], ...]:
    path = tmp_path / "mounts"
    path.write_text(FAKE_MOUNTS, encoding="utf-8")
    return file_watch.read_mount_table(path)


def _is_network(table, path: str, monkeypatch: pytest.MonkeyPatch) -> bool:
    monkeypatch.setattr(file_watch, "_mount_table_cache", table)
    return file_watch.path_is_on_network_mount(path)


@pytest.mark.parametrize(
    ("path", "expected", "why"),
    [
        ("/mnt/online/仕事/メモ.txt", True, "CIFS (NAS)。実機で不具合が出た形"),
        ("/mnt/online", True, "マウント点そのもの"),
        ("/mnt/gdrive/Drive/メモ.txt", True, "rclone (FUSE)"),
        ("/srv/nfs/共有/メモ.txt", True, "NFS"),
        ("/home/someone/メモ.txt", False, "ローカル (ext4)。inotify で足りる"),
        ("/boot/efi/x", False, "ローカル (vfat)"),
        ("/mnt/windows/x.txt", False, "fuseblk はローカルのブロックデバイス"),
        (
            "/mnt/online/local-disk/x.txt",
            False,
            "NAS の中に重ねたローカル（長い方のマウント点が勝つ）",
        ),
        ("/mnt/onlineXYZ/x.txt", False, "名前が前方一致するだけの別フォルダ"),
        (
            "/mnt/my disk/x.txt",
            True,
            "空白を含むマウント点 (\\040) を復元できている。復元しないと "
            "このフォルダだけ判定が外れ、NAS なのに見回られない",
        ),
        (
            "/mnt/my\\040disk/x.txt",
            False,
            "エスケープのまま書いたパスは別物（復元後の名前で比べている）",
        ),
    ],
)
def test_network_mount_detection(
    mount_table, path: str, expected: bool, why: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``/proc/mounts`` からの判定が、ネットワークとローカルを取り違えない。

    取り違えたときの壊れ方は左右で違う。**ネットワークをローカルと見れば、
    外部変更に気づかない**（今回の不具合そのもの）。**ローカルを
    ネットワークと見れば、無駄な ``stat`` で遅くなる**。
    """
    assert _is_network(mount_table, path, monkeypatch) is expected, why


def test_longest_mount_point_wins(mount_table) -> None:
    """マウント表は長いマウント点から順に並ぶ（前方一致の判定がそれに依る）。"""
    lengths = [len(mount_point) for mount_point, _ in mount_table]
    assert lengths == sorted(lengths, reverse=True)


def test_automount_placeholder_does_not_hide_the_real_mount(mount_table) -> None:
    """同じマウント点が 2 行あるときは、**後の行（実体）**を採る。

    `x-systemd.automount` を付けた NAS は ``/proc/mounts`` に 2 行出る：
    受け口の ``autofs`` が先、実際に繋がっている ``cifs`` が後。
    **先勝ちにすると autofs を見てローカルと判定し、NAS のファイルが
    見回りから外れる**（2026-10-19 に実機で発生。外部変更に気づかず、
    「再読み込みしますか？」が出なかった）。長さで並べ替えるだけでは
    同じ長さなので直らない、というのがこの穴の正体。
    """
    assert [entry for entry in mount_table if entry[0] == "/mnt/online"] == [
        ("/mnt/online", True)
    ]


def test_unreadable_mount_table_falls_back_to_local(tmp_path: Path) -> None:
    """``/proc/mounts`` が読めない環境でも落ちず、「全部ローカル」に倒れる。

    倒れた先が「ローカル」なら、動きは今までどおり（inotify だけ）になる。
    """
    assert file_watch.read_mount_table(tmp_path / "ありません") == ()


def test_mount_table_falls_back_to_local_for_any_read_error(tmp_path: Path) -> None:
    """``/proc/mounts`` が「無い」以外の理由で読めなくても、空に倒れること。

    すぐ上の :func:`test_unreadable_mount_table_falls_back_to_local` は
    **無いパス（``FileNotFoundError``）しか通らない**ので、守りを
    ``except FileNotFoundError:`` へ狭めても誰も気づけなかった
    （93 回目に変異 ``fw-mounts-only-catches-missing`` で判明）。

    「無い」以外も倒れないことを縛るのが大事なのは、ここが
    **タブを開くたびに通る道**だからである。読めないまま例外が外へ出ると、
    ネットワーク上のファイルの見回りどころか**ファイルを開くだけで落ちる**。
    ``/proc`` を絞った容れ物（`hidepid`・`/proc` を渡していない
    コンテナ）や、``/proc`` が無い環境の代わりに変なパスを掴まされた場合に
    実際に起こりうる。

    ここでディレクトリを食わせているのは、**``IsADirectoryError`` が
    ``OSError`` であって ``FileNotFoundError`` ではない**うえ、
    ``chmod`` と違って**root でも必ず失敗する**ためである
    （テストが root で走る容れ物では ``chmod 000`` は素通りしてしまう）。
    """
    directory = tmp_path / "mounts-is-a-directory"
    directory.mkdir()

    # 念のため、狙った種類の失敗になっていることを確かめておく
    # （ここが FileNotFoundError になっていると、このテストは
    # 上のテストと同じものを 2 回見ているだけになる）。
    with pytest.raises(OSError) as caught:
        directory.read_text(encoding="utf-8")
    assert not isinstance(caught.value, FileNotFoundError)

    assert file_watch.read_mount_table(directory) == ()


def test_malformed_mount_lines_are_skipped(tmp_path: Path) -> None:
    """列の足りない行は読み飛ばす（1 行壊れていても判定全体を失わない）。"""
    path = tmp_path / "mounts"
    path.write_text(
        "壊れた行\n\n//nas/share /mnt/nas cifs rw 0 0\n", encoding="utf-8"
    )
    assert file_watch.read_mount_table(path) == (("/mnt/nas", True),)


def test_mount_table_is_read_only_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """マウント表は控えから使う（タブを開くたびに ``/proc/mounts`` を読まない）。"""
    reads: list[int] = []

    def counted(*_args, **_kwargs):
        reads.append(1)
        return ()

    monkeypatch.setattr(file_watch, "_mount_table_cache", None)
    monkeypatch.setattr(file_watch, "read_mount_table", counted)

    file_watch.mount_table()
    file_watch.mount_table()
    file_watch.mount_table()

    assert len(reads) == 1


def test_real_mount_table_is_usable(monkeypatch: pytest.MonkeyPatch) -> None:
    """本物の ``/proc/mounts`` も読めること（作りものだけで満足しない）。

    この環境にネットワークマウントは無いので、中身までは縛れない。
    **ここで見るのは「読めて、`/` が載っていて、落ちない」こと**だけ。
    """
    monkeypatch.setattr(file_watch, "_mount_table_cache", None)
    table = file_watch.mount_table()

    assert table  # 1 行も読めなければ、判定は常にローカルへ倒れる
    assert any(mount_point == "/" for mount_point, _ in table)
    assert file_watch.path_is_on_network_mount(__file__) is False


def test_poll_after_qt_teardown_is_ignored(
    qtbot, sample: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Qt 側 (C++) が片付いた後に 45 秒の見回りが発火しても、落ちないこと。

    ``closeEvent`` を通らずにウィンドウが片付けられる経路（テストの後始末
    など）では、タイマーを止める手が回らない。そのまま ``self.isHidden()``
    へ触ると ``Internal C++ object (MainWindow) already deleted`` の
    ``RuntimeError`` になる。

    **デバウンスの側で実際に踏んだ形**（``tests/test_file_reload.py`` の
    ``test_pending_reload_after_teardown_is_ignored``）だが、**こちらの
    壊れ方はそちらより悪い**。あちらは「変更が届いたとき 1 回」だけだが、
    こちらは :data:`~editor_app.file_watch.NETWORK_POLL_INTERVAL_MS`
    ごとに**何度でも**発火するので、片付け漏れが 1 つあるだけで
    45 秒おきに例外が出続ける。
    """
    import shiboken6
    from PySide6.QtCore import QCoreApplication

    # 自分で片付けるので ``window``（pytest-qt に後始末を任せるフィクスチャ）は
    # 使わない。先に消してあると、pytest-qt の後始末が落ちる。
    window = MainWindow()
    window.show()
    _pretend_network(monkeypatch, sample)
    window.open_path(sample)
    messages = _patch_prompt(monkeypatch, QMessageBox.StandardButton.Yes)
    _rewrite(sample, "片付けた後に書き換わった、もっと長い内容\n")

    # pytest-qt の後始末と同じ形で Qt 側だけ消す（Python 側の窓口は残る）。
    window.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert shiboken6.isValid(window) is False

    window._poll_network_files()  # 例外が飛ばないことが見張りたいこと

    assert messages == []


def test_an_empty_mount_table_decides_everything_is_local(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """マウント表が空のときは、**判定そのもの**が「ローカル」に倒れること。

    ``/proc`` が無い環境では :func:`~editor_app.file_watch.read_mount_table`
    が空を返す。そこから先、``path_is_on_network_mount`` が
    「どのマウント点にも前方一致しなかった」ときに何を返すかまでが
    この機能の倒れ方を決める。

    **倒れる先を取り違えると、倒れ方は「今までどおり」では済まない**。
    ここで ``True`` に倒れると、``/proc`` の無い環境では**開いている
    すべてのタブ**が 45 秒ごとに ``stat`` され、
    `docs/performance-notes.md` の「タブが増えるほど重くなる」不具合を
    そのまま呼び戻す。

    上の ``test_unreadable_mount_table_falls_back_to_local`` が見ているのは
    「表が空になること」までで、**そこから先の判定**はこちらで見る。
    """
    assert _is_network((), "/mnt/online/仕事/メモ.txt", monkeypatch) is False


def test_a_relative_path_is_not_taken_for_a_network_file(
    mount_table, monkeypatch: pytest.MonkeyPatch
) -> None:
    """相対パスは、どのマウント点にも前方一致しない＝ローカル扱いになること。

    タブの ``path`` は :func:`~editor_app.fileio.resolve_path` を通した
    絶対パスなので、普段ここへは来ない。それでも倒れる先を固定しておく
    のは、``/`` が必ず前方一致する本物の ``/proc/mounts`` では
    「どれにも当たらなかったときの戻り値」が**一度も通らない**ため
    （＝取り違えても誰も気づけない）。
    """
    assert _is_network(mount_table, "メモ.txt", monkeypatch) is False


# ----------------------------------------------------------------------
# 見回りが遅かったら診断ログに残す（固まり調査、2026-10-20）
# ----------------------------------------------------------------------
class _SlowStat:
    """``file_signature`` をパスごとに決めた秒数だけ「遅く」する。

    本当に眠らせる代わりに、見回りが使う時計
    (:data:`~editor_app.file_watch._poll_clock`) を進める。
    """

    def __init__(self, monkeypatch: pytest.MonkeyPatch, delays: dict[Path, float]) -> None:
        self.now = 0.0
        self.delays = {str(path): seconds for path, seconds in delays.items()}
        real = file_watch.file_signature

        def slow_signature(path: Path):
            self.now += self.delays.get(str(path), 0.0)
            return real(path)

        monkeypatch.setattr(file_watch, "_poll_clock", lambda: self.now)
        monkeypatch.setattr(file_watch, "file_signature", slow_signature)


@pytest.fixture
def diagnostics_log(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    logged: list[str] = []
    monkeypatch.setattr(file_watch, "log_diagnostic", logged.append)
    return logged


def _open_network_files(
    window: MainWindow, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, count: int
) -> list[Path]:
    paths = []
    for index in range(count):
        path = tmp_path / f"共有{index}.txt"
        path.write_text(f"{index}\n", encoding="utf-8")
        paths.append(path)
    _pretend_network(monkeypatch, *paths)
    for path in paths:
        assert window.open_path(path) is not None
    return paths


def test_slow_poll_logs_the_slowest_files(
    window: MainWindow,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    diagnostics_log: list[str],
) -> None:
    """遅かったら、合計・件数・遅い順 3 件を 1 行で残す。

    「どのマウント先が遅いのか」が分かれば足りるので 3 件まで。全部書くと
    タブの数だけ並んで読めなくなる。
    """
    paths = _open_network_files(window, tmp_path, monkeypatch, 4)
    _SlowStat(
        monkeypatch,
        {paths[0]: 0.010, paths[1]: 0.040, paths[2]: 0.005, paths[3]: 0.100},
    )

    window._poll_network_files()

    assert len(diagnostics_log) == 1
    message = diagnostics_log[0]
    assert "155ms かかりました" in message
    assert "4 件 stat" in message
    detail = message.split("遅い順: ", 1)[1]
    assert detail == f"100ms {paths[3]}、40ms {paths[1]}、10ms {paths[0]}）"


def test_fast_poll_logs_nothing(
    window: MainWindow,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    diagnostics_log: list[str],
) -> None:
    """普段（速いとき）は 1 行も書かない。毎回書くと 45 秒ごとに記録が育つ。"""
    paths = _open_network_files(window, tmp_path, monkeypatch, 2)
    _SlowStat(monkeypatch, {paths[0]: 0.030, paths[1]: 0.069})

    window._poll_network_files()

    assert diagnostics_log == []


def test_poll_of_exactly_the_slow_limit_is_logged(
    window: MainWindow,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    diagnostics_log: list[str],
) -> None:
    paths = _open_network_files(window, tmp_path, monkeypatch, 2)
    _SlowStat(monkeypatch, {paths[0]: 0.05, paths[1]: 0.05})

    window._poll_network_files()

    assert len(diagnostics_log) == 1


def test_slow_poll_counts_only_the_files_it_stat_ed(
    window: MainWindow,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    diagnostics_log: list[str],
) -> None:
    """ローカルのタブ・無題のタブは見回らないので、件数にも入れない。"""
    shared = tmp_path / "共有.txt"
    shared.write_text("共有\n", encoding="utf-8")
    local = tmp_path / "ローカル.txt"
    local.write_text("ローカル\n", encoding="utf-8")
    _pretend_network(monkeypatch, shared)
    window.open_path(shared)
    window.open_path(local)
    _SlowStat(monkeypatch, {shared: 0.2, local: 5.0})

    window._poll_network_files()

    assert len(diagnostics_log) == 1
    assert "200ms かかりました" in diagnostics_log[0]
    assert "1 件 stat" in diagnostics_log[0]
    assert str(local) not in diagnostics_log[0]


def test_slow_poll_limit_is_a_noticeable_pause() -> None:
    """記録のしきい値は「引っかかり」と感じ始める程度の 0.05〜0.5 秒。

    小さすぎると毎回書かれて肝心の記録が埋もれ、大きすぎると 1 秒の
    固まりの中で見回りが占めていた分を見落とす。
    """
    assert 0.05 <= file_watch.SLOW_POLL_SECONDS <= 0.5


# ----------------------------------------------------------------------
# 見回りを画面とは別のスレッドで行う（引き継ぎ ⑮、2026-10-22）
#
# 実機（rclone の Google Drive）では ``stat`` 1 件が 300〜430ms、負荷の
# かかった状態では**最悪 30 秒**かかっており、45 秒おきの見回りと最前面に
# 出した瞬間の見回りが、そのまま「画面が 1〜3 秒固まる」症状になっていた
# （見張り `diagnostics.py` が 1 時間 40 分で 92 回捕まえ、うち 77 回が
# この見回り）。そこで ``stat`` を別スレッドへ出した。
#
# ここで見張るのは次の 4 つである。
#
# 1. **本当に別のスレッドで走るか**（＝画面が止まらないか）
# 2. **見回りを重ねないか** — 返らない ``stat`` が 45 秒ごとに積み上がると、
#    30 秒返らないスレッドが何本も生きることになる
# 3. **戻ってくるまでに変わった状況を取り違えないか** — 閉じたウィンドウ・
#    閉じたタブ・**その間に保存し直されたタブ**
# 4. **アプリの終了を待たせないか**（daemon スレッドであること）
# ----------------------------------------------------------------------
class _DeferredPoll:
    """見回りを溜めておき、好きなときに走らせる。

    「``stat`` から結果が戻るまでの間に状況が変わった」場面を、本物の
    スレッドの間合いに頼らず確実に作るための仕掛け。``run()`` を呼ぶまで
    ``stat`` も結果の配達も起きないので、**その手前でタブを閉じたり
    保存し直したり**できる。
    """

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.jobs: list = []
        monkeypatch.setattr(file_watch, "_poll_executor", self.jobs.append)

    def run(self) -> None:
        jobs, self.jobs = self.jobs, []
        for job in jobs:
            job()


@pytest.mark.real_poll_thread
def test_the_poll_stats_on_another_thread_and_still_finds_the_change(
    qtbot, window: MainWindow, sample: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """**本物のスレッド**で端から端まで通す（差し替えなし）。

    見張るのは 2 つ。``stat`` が**画面のスレッドでは走っていない**こと
    （これが引き継ぎ ⑮ の目的そのもの）と、それでも変更にちゃんと気づいて
    今までと同じ道（``_pending_reload_paths``）へ合流すること。
    """
    window.open_path(sample)
    _pretend_network(monkeypatch, sample)
    threads: list[threading.Thread] = []
    real = file_watch.file_signature

    def recording_signature(path: Path):
        threads.append(threading.current_thread())
        return real(path)

    monkeypatch.setattr(file_watch, "file_signature", recording_signature)
    _rewrite(sample, "別のマシンが書き換えた内容\n")

    window._poll_network_files()

    qtbot.waitUntil(lambda: str(sample) in window._pending_reload_paths, timeout=5000)
    assert threads, "stat が 1 回も走っていない"
    assert threading.main_thread() not in threads, (
        "stat が画面のスレッドで走っている（＝画面が止まる）"
    )


@pytest.mark.real_poll_thread
def test_the_poll_returns_at_once_even_when_stat_is_slow(
    qtbot,
    window: MainWindow,
    sample: Path,
    monkeypatch: pytest.MonkeyPatch,
    diagnostics_log: list[str],
) -> None:
    """``stat`` が 1 秒かかっても、見回りの呼び出しは**すぐ戻る**。

    実機の症状（45 秒おきに画面が 1〜3 秒止まる）を直接写したテスト。
    ここが遅いままだと、タイマーから呼ばれた瞬間と最前面に出した瞬間に
    画面が止まる。**戻ってきたあとに、ちゃんと変更が積まれること**まで
    見る（速さと引き換えに気づけなくなっていないこと）。
    """
    window.open_path(sample)
    _pretend_network(monkeypatch, sample)
    real = file_watch.file_signature

    def slow_signature(path: Path):
        time.sleep(1.0)
        return real(path)

    monkeypatch.setattr(file_watch, "file_signature", slow_signature)
    _rewrite(sample, "遅い共有フォルダのファイル\n")

    started = time.perf_counter()
    window._poll_network_files()
    elapsed = time.perf_counter() - started

    assert elapsed < 0.2, f"見回りの呼び出しで {elapsed:.2f} 秒止まった"
    qtbot.waitUntil(lambda: str(sample) in window._pending_reload_paths, timeout=5000)


@pytest.mark.real_poll_thread
def test_polls_do_not_pile_up_while_one_is_still_running(
    qtbot, window: MainWindow, sample: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """見回り中にまた呼ばれても、**新しい見回りは始めない**。

    rclone/CIFS の ``stat`` は相手が応答しないと何十秒も返らないことが
    あり（実機で 1 件 30 秒）、45 秒おきのタイマーと最前面化が重なると
    返らないスレッドが積み上がる。**終わったあとは、また始められること**
    まで見る（旗を下ろし忘れると外部変更に二度と気づかなくなる）。
    """
    window.open_path(sample)
    _pretend_network(monkeypatch, sample)
    release = threading.Event()
    calls: list[Path] = []
    real = file_watch.file_signature

    def blocking_signature(path: Path):
        calls.append(path)
        release.wait(10)
        return real(path)

    monkeypatch.setattr(file_watch, "file_signature", blocking_signature)

    window._poll_network_files()
    qtbot.waitUntil(lambda: len(calls) == 1, timeout=5000)

    window._poll_network_files()  # 45 秒のタイマーが来た
    window._poll_network_files()  # 最前面に出した
    assert len(calls) == 1, "返ってきていない見回りに重ねて stat している"

    release.set()
    qtbot.waitUntil(lambda: not window._network_poll_running, timeout=5000)

    window._poll_network_files()
    qtbot.waitUntil(lambda: len(calls) == 2, timeout=5000)
    # 2 回目が終わるまで待ってから抜ける（ウィンドウが片付けられた後に
    # 結果が届く形は、別のテストで見張っている）。
    qtbot.waitUntil(lambda: not window._network_poll_running, timeout=5000)


def test_a_result_for_a_closed_tab_is_thrown_away(
    window: MainWindow, sample: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """見に行っている間にタブが閉じたら、その結果は捨てる。"""
    window.open_path(sample)
    _pretend_network(monkeypatch, sample)
    deferred = _DeferredPoll(monkeypatch)

    window._poll_network_files()
    _rewrite(sample, "見に行っている間に書き換わった\n")
    window.tabs.removeTab(0)

    deferred.run()

    assert window._pending_reload_paths == set()


def test_handling_a_result_does_not_touch_the_slow_folder_again(
    window: MainWindow, sample: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """結果を受け取る側は、**画面のスレッドでファイルシステムに触らない**。

    見回りの ``stat`` を別スレッドへ出しても、結果を扱うところで遅い
    フォルダに触っていては意味が無い。踏みやすいのは
    :meth:`_find_editor_for_watched_path` で、**タブが見つからないと
    ``resolve_path`` で探し直す**——これはパスの各階層への ``lstat`` で、
    rclone では 1 回 300〜430ms かかる（＝引き継ぎ ⑮ で消したはずの
    「固まり」がそのまま戻る）。見回りに渡しているパスは既に resolve
    済みなので、探し直す必要は無い。

    **タブが閉じている場合**を使うのが肝。開いたままだと最初の引きで
    見つかってしまい、探し直しの道を 1 度も踏まない。
    """
    window.open_path(sample)
    _pretend_network(monkeypatch, sample)
    deferred = _DeferredPoll(monkeypatch)

    window._poll_network_files()
    window.tabs.removeTab(0)
    deferred.run()  # ここで stat（別スレッド側の分）は済ませておく

    # 片付いた後の結果を、もう一度同じ形で流し込む（数えるのはこちらだけ）。
    counter = _StatCounter()
    with monkeypatch.context() as patch:
        counter.install(patch)
        window._handle_network_poll_result([(str(sample), (1, 1), None)])

    assert counter.count == 0


def test_a_result_for_a_closed_window_is_thrown_away(
    make_window, sample: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """見に行っている間にウィンドウが閉じたら、何も訊かない。

    ``stat`` が 30 秒返らないことがある＝**閉じたあとに結果が届くのは
    珍しい事故ではない**。既存の「閉じたウィンドウは見回らない」
    (`test_polling_a_closed_window_does_not_ask`) の、結果が戻る側の対。
    """
    window = make_window()
    window.open_path(sample)
    _pretend_network(monkeypatch, sample)
    deferred = _DeferredPoll(monkeypatch)
    messages = _patch_prompt(monkeypatch, QMessageBox.StandardButton.Yes)

    window._poll_network_files()
    _rewrite(sample, "見に行っている間に書き換わった\n")
    window.close()

    deferred.run()

    assert window._pending_reload_paths == set()
    assert messages == []


def test_a_result_from_before_the_tab_was_saved_is_thrown_away(
    window: MainWindow, sample: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """見に行った**後に**そのタブが保存・読み直しをしたら、結果は古い。

    捨てないと、自分の保存を外部変更と取り違える道ができる。最後には
    :meth:`_maybe_reload_changed_file` が本文と見比べるので確認ダイアログ
    までは出ないが、**ファイル全体の読み込みが無駄に走る＝また画面が
    止まる**（しかも遅い共有フォルダのファイルで）。
    """
    editor = window.open_path(sample)
    _pretend_network(monkeypatch, sample)
    deferred = _DeferredPoll(monkeypatch)
    # 見回りが持ち帰る札＝「見に行った時点のディスク」。タブが知っている
    # 札とも、このあと保存される姿とも違う値にしておく。
    monkeypatch.setattr(file_watch, "file_signature", lambda path: (1, 1))

    window._poll_network_files()
    # 見に行っている間に、このタブが保存し直した（札が進む）。
    _rewrite(sample, "自分で保存し直した内容\n")
    editor.remember_disk_state()

    deferred.run()

    assert window._pending_reload_paths == set()


@pytest.mark.real_poll_thread
def test_a_poll_in_flight_survives_the_window_being_torn_down(
    sample: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """見回りの最中にウィンドウが片付けられても、別スレッドが例外で死なない。

    ``stat`` が 30 秒返らないことがある以上、**その間にアプリを閉じられる
    のは珍しい事故ではない**。結果の返し口はウィンドウの子なので一緒に
    片付けられ、そこへ ``emit`` すると ``RuntimeError`` になる——別スレッド
    の中で起きるので誰も受け取らず、「閉じるたびにスタックトレースが出る」
    形で表に出る（pytest は拾った例外を警告にし、`pytest.ini` の
    ``filterwarnings = error`` が赤にするので、このテストが見張りになる）。

    ``make_window`` を使わずに ``MainWindow()`` を直に作るのは、自分から
    片付けたいため（pytest-qt に登録したウィジェットを自分で消すと、
    後始末の側が ``already deleted`` で落ちる）。
    """
    window = MainWindow()
    window.show()
    window.open_path(sample)
    _pretend_network(monkeypatch, sample)
    release = threading.Event()
    entered = threading.Event()
    threads: list[threading.Thread] = []
    real = file_watch.file_signature

    def blocking_signature(path: Path):
        threads.append(threading.current_thread())
        entered.set()
        release.wait(10)
        return real(path)

    monkeypatch.setattr(file_watch, "file_signature", blocking_signature)

    window._poll_network_files()
    assert entered.wait(5), "別スレッドが stat に入らなかった"

    window.close()
    window.deleteLater()
    # ``processEvents()` では ``DeferredDelete`` は流れない（この環境の癖は
    # PROGRESS.md の「ルーティーンが毎回ハマるところ」にある）。
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert not shiboken6.isValid(window)

    release.set()
    threads[0].join(5)
    assert not threads[0].is_alive(), "見回りのスレッドが終わらなかった"


def test_a_result_arriving_after_qt_teardown_is_ignored(
    sample: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Qt 側 (C++) が片付いた後に見回りの結果が届いても、落ちないこと。

    ``test_poll_after_qt_teardown_is_ignored`` の、**結果が戻る側**の対。
    ``stat`` は 30 秒返らないことがあるので、別スレッドが結果を持ち帰る
    頃にはウィンドウの Qt 側が消えていることがある。そのまま
    ``self.isHidden()`` へ触ると ``Internal C++ object (MainWindow)
    already deleted`` の ``RuntimeError`` になる。

    （Qt のシグナルは受け手が消えれば自分で切れるので、普段ここへは
    来ない。それでも確かめておくのは、**この穴は「45 秒おきに例外が
    出続ける」形でしか表に出ない**＝気づいたときには既に起きている
    類のものだから。見回りの入口の側は実際に踏んだ形がある。）
    """
    window = MainWindow()
    window.show()
    _pretend_network(monkeypatch, sample)
    editor = window.open_path(sample)
    before = editor.disk_signature
    messages = _patch_prompt(monkeypatch, QMessageBox.StandardButton.Yes)

    window.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert shiboken6.isValid(window) is False

    # 例外が飛ばないことが見張りたいこと。
    window._handle_network_poll_result([(str(sample), (1, 1), before)])

    assert messages == []


@pytest.mark.real_poll_thread
def test_polling_runs_in_a_real_thread_by_default() -> None:
    """既定の走らせ方は**別スレッド**であること。

    このファイルの大半のテストは ``_poll_executor`` を「その場で走らせる」
    形に差し替えている（`poll_inline`）。差し替えたままの値が製品の既定に
    なってしまったら、**テストは全件緑のまま実機の画面が止まる**ので、
    既定そのものをここで縛る。
    """
    assert file_watch._poll_executor is file_watch._run_poll_in_thread


def test_the_poll_thread_does_not_hold_up_quitting() -> None:
    """見回りのスレッドは daemon ＝ ``stat`` が返らなくてもアプリを閉じられる。

    実機では 1 件の ``stat`` が 30 秒返らないことがある。daemon でないと、
    その間に閉じようとしたアプリが**終わるまで消えない**。
    """
    seen: list[threading.Thread] = []
    done = threading.Event()

    def work() -> None:
        seen.append(threading.current_thread())
        done.set()

    file_watch._run_poll_in_thread(work)

    assert done.wait(5), "別スレッドが走らなかった"
    assert seen[0] is not threading.main_thread()
    assert seen[0].daemon is True
