"""ウィンドウ内の全タブを横断する検索・置換のミックスイン (機能 6・7).

``MainWindow`` から「Ctrl+F の検索」と「Ctrl+H の置換」だけを切り出したもの
（`view_settings.py` / `file_watch.py` と同じ切り出し方）。**検索・置換に
関する変更は、`main_window.py` ではなくこのモジュールに書くこと。**

役割の分かれ方は 3 層になっている。

1. `textsearch.py` … 文字列としての検索（Python の文字位置と Qt の
   UTF-16 位置の違いを吸収する。ウィジェットを知らない）
2. `search_panel.py` … 検索パネルの見た目と、ヒット一覧の持ち回り
   （どのタブを検索するかは知らない）
3. このモジュール … 上の 2 つとタブ（``self.editors()``）をつなぐ。
   「全タブを回して検索する」「ヒットへジャンプする」「置換する」
   「本文が変わったら検索し直す」がここ

**このモジュールを触るときの注意**（過去に不具合として出たもの）:

- 検索結果は「検索した時点」ではなく「今の本文」に対して正しくなければ
  ならない。本文の編集・タブの並べ替え・ウィンドウ間移動のあとに古い
  ``SearchMatch`` で置換すると、本文の関係ない場所を書き換えてしまう。
  最後の歯止めが :meth:`SearchReplaceMixin._apply_replacement` の
  ``expected`` 照合なので、これを外さないこと。
- インクリメンタルサーチはしない（実機フィードバックで、実際のファイルでは
  1 文字ごとの全タブ走査が重すぎたため）。検索が走るのは「利用者が明示的に
  検索したとき」と「既に検索した語で検索し直すとき」だけ。

``MainWindow`` にミックスインとして混ぜて使う。``self.tabs``・
``self.editors()``・``self.current_editor()``・``self._tab_title()``・
``self.open_windows()`` に依存する。
"""

from __future__ import annotations

import time

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QTextCursor
from PySide6.QtWidgets import QApplication

from .dialogs import ProgressReporter, prompt_int
from .editor import center_cursor_vertically, document_text
from .search_panel import NEWLINE_GLYPH, SearchMatch, SearchPanel
from .settings import (
    load_beep_on_no_match,
    save_beep_on_no_match,
    save_search_input_lines,
)
from .textsearch import (
    LineNumbers,
    find_matches,
    fold_case,
    line_snippet,
    utf16_length,
)

#: 本文が編集されてから検索し直すまでの待ち時間 (ms)。連続入力の途中で
#: 何度も全タブを走査しないよう、最後の入力からこれだけ待ってまとめて行う。
SEARCH_REFRESH_DELAY_MS = 200

#: 検索し直すのにこれ以上かかったら「重い検索」とみなし、本文の編集への
#: 追随をやめる (ms)。1 文字打つたびに固まるのを防ぐための安全弁。
SLOW_SEARCH_REFRESH_MS = 300

#: 1 タブあたり、本文中にハイライトする検索ヒットの上限。ありふれた語で
#: 何千件もヒットすると ``QTextEdit.ExtraSelection`` を組み立てて
#: ``setExtraSelections()`` に渡すだけで重くなるため、ハイライトだけを
#: 間引く。**件数表示・ジャンプ・置換は全件を対象にしたままにすること**
#: （間引きが検索結果の正しさに影響してはいけない）。
MAX_HIGHLIGHTED_MATCHES = 500

#: 全置換で、この件数ごとに Qt へ制御を戻す（進み具合の描き直しと「中止」
#: ボタンの受け付け）。小さくするほど反応がよくなるが、そのぶん置換自体は
#: 遅くなる。2 万件で 100 回ほど戻る見当。
REPLACE_BATCH_SIZE = 200

#: 全置換の対象がこの件数を超えたら、進み具合の窓（中止つき）を出して
#: 少しずつ置換する。これ以下なら一瞬で終わるので、今までどおり黙って
#: 一気に置換する（窓が一瞬ちらつく方が鬱陶しいため）。
REPLACE_PROGRESS_MIN_MATCHES = 1000


def beep() -> None:
    """OS の警告音を 1 回鳴らす（引き継ぎ ⑪ の「ヒットなしの音」の出口）。

    ``QApplication.beep()`` はプラットフォームの標準的な警告音を鳴らすだけ
    なので、**追加の依存も音声ファイルも要らない**（「シンプルなエディタ」
    という方針に合わせて、わざわざ再生用のライブラリは入れない）。

    **テストはこの関数を差し替えて「鳴らそうとしたか」だけを見る**
    （開発環境には音のデバイスが無く、実際に鳴ったかは確かめられない）。
    処理をこの関数から動かすときは、差し替え先も直すこと。

    ``QApplication`` がまだ無い場面（起動前・後片付けの後）で呼ばれても
    落ちないように、インスタンスの有無を確かめてから鳴らす。
    """
    if QApplication.instance() is None:
        return
    QApplication.beep()


def _selection_matches(cursor: QTextCursor, expected: str) -> bool:
    """カーソルが選択している文字列が、検索語 ``expected`` と同じかを返す。

    ``QTextCursor.selectedText()`` は改行を U+2029（段落区切り）で返すため、
    本文と同じ ``\\n`` に直してから比べる。大小文字の扱いは検索
    (:meth:`SearchReplaceMixin.search_all_tabs`) と同じ ``fold_case`` に揃える。
    """
    selected = cursor.selectedText().replace("\u2029", "\n")
    return fold_case(selected) == fold_case(expected)


def _next_match_index(
    matches: list[SearchMatch], editor_index: int, position: int
) -> int | None:
    """``editor_index`` 番目のタブの ``position`` より後ろで、最初のマッチの番号。

    「置換」で 1 件置換したあと、次に指す 1 件を選ぶのに使う（引き継ぎ
    ⑲ の 1）。``position`` には **置換後の文字列の終わり**（Qt の位置）を
    渡す。置換した文字列の長さが変わっても、検索し直した結果の中で
    探すので、同じタブの後ろのマッチの位置はずれない。置換後の文字列に
    検索語が含まれていても、その中は飛ばす。

    同じタブに無ければ後ろのタブの最初のマッチ、どこにも無ければ先頭へ
    回る（Enter の回り方と同じ）。マッチが無ければ None。
    ``matches`` はタブ順・位置順に並んでいること（:meth:`search_all_tabs`
    の結果のとおり）。
    """
    for index, match in enumerate(matches):
        if match.editor_index > editor_index or (
            match.editor_index == editor_index and match.position >= position
        ):
            return index
    return 0 if matches else None


class SearchReplaceMixin:
    """ウィンドウ内の全タブを横断する検索 (Ctrl+F)・置換 (Ctrl+H)。"""

    def _setup_search_panel(self) -> None:
        """検索パネルと、検索し直し用のタイマーを用意する。

        ``MainWindow.__init__`` から、タブ (``self.tabs``) を作ったあとに
        1 度だけ呼ぶこと。
        """
        # メインウィンドウには埋め込まず、独立したフローティングウィンドウにする
        # （EmEditor のように、置換モードでは欄が増えて縦に伸びる）。
        self.search_panel = SearchPanel(self)
        self.search_panel.setWindowFlag(Qt.WindowType.Tool, True)
        self.search_panel.setWindowTitle("検索・置換")
        self.search_panel.hide()
        # 「利用者が明示的に検索した」ときだけ、ヒット 0 件を音で知らせたい
        # （本文の編集に追随した検索し直しでは鳴らさない）ので、
        # search_requested は _run_search に直結せず、印を立てる側を通す。
        self.search_panel.search_requested.connect(self._on_search_requested)
        self.search_panel.match_activated.connect(self._on_search_match_activated)
        self.search_panel.replace_one_requested.connect(self._replace_current_match)
        self.search_panel.replace_all_requested.connect(self._replace_all_matches)
        self.search_panel.closed.connect(self.close_search_panel)

        # 検索結果は「いつ検索したか」ではなく「今の本文」に対して正しく
        # なければならない（古い結果のまま置換すると、本文の別の場所を
        # 書き換えてしまう）。本文が編集されたら検索し直す。1 文字ごとに
        # 全タブを走査すると入力が重くなるので、少しだけ待ってまとめて
        # 実行する。
        self._search_refresh_timer = QTimer(self)
        self._search_refresh_timer.setSingleShot(True)
        self._search_refresh_timer.setInterval(SEARCH_REFRESH_DELAY_MS)
        self._search_refresh_timer.timeout.connect(self._refresh_search_results)
        #: 置換の実行中は、自分で加えた変更で検索し直さないよう止めておく。
        self._suspend_search_refresh = False
        #: 本文の編集に追随して検索し直すかどうか（重い検索では自動で降りる。
        #: :meth:`_run_search` を参照）。
        self._auto_refresh_on_edit = True

        # タブの並べ替えでも SearchMatch.editor_index がずれるので検索し直す。
        self.tabs.tabMoved.connect(self._on_tab_set_changed)

    # ------------------------------------------------------------------
    # 機能 6: ウィンドウ内の全タブを横断する検索 (Ctrl+F)
    # ------------------------------------------------------------------
    def show_search_panel(self) -> None:
        """検索・置換パネルを開く (Ctrl+F)。"""
        self._open_search_panel()

    def show_replace_panel(self) -> None:
        """検索・置換パネルを開く (Ctrl+H)。

        Ctrl+F と同じパネルを開く（置換行は常に出ている）。分けていた頃は、
        Ctrl+H のあとに Ctrl+F すると置換用の大きさのまま検索用の中身に
        なって気持ちが悪かった（2026-10-20 実機フィードバック）。
        メニュー項目とショートカットは、慣れた操作のまま残してある。
        """
        self._open_search_panel()

    def _open_search_panel(self) -> None:
        """パネルを開いて検索欄にフォーカスする。**検索はしない。**

        本文で選択中の文字列を検索欄へ流し込むこともしない（2026-10-20、
        利用者の判断で廃止）。検索欄には前回の語が残っているので、
        そのまま Enter を押せばその語で検索される。

        開いたときに検索しないのは、固まり対策。以前は開くたびに検索欄の
        語で全タブを検索しており、ありふれた語だと 1 秒近く画面が止まった。
        パネルを前面に出す依頼 (activateWindow) は後から効くため、止まって
        いる間に打った Ctrl+V が**元のタブの本文に貼り付いてしまった**
        （2026-10-20 実機報告。15.6 万行＋22 タブ・22 万件ヒットで 942ms を
        実測）。
        """
        if not self.search_panel.isVisible():
            # 閉じている間の結果は本文の編集に追随していない（古い）。
            # 前回の語は検索欄に残したまま「まだ検索していない」状態に戻し、
            # Enter で検索してもらう。
            self.search_panel.forget_results()
        self.search_panel.show()
        # search_panel は独立したフローティングウィンドウなので、
        # focus_input() で Qt 内部のフォーカスを合わせるだけでは
        # OS 側のキーボード入力先が本体ウィンドウのままになることがある。
        # raise_()/activateWindow() で実際にアクティブウィンドウにする。
        self.search_panel.raise_()
        self.search_panel.activateWindow()
        self.search_panel.focus_input()

    def close_search_panel(self) -> None:
        """検索パネルを閉じて、ハイライトを消し、現在のタブへフォーカスを戻す。"""
        self._search_refresh_timer.stop()
        self.search_panel.hide()
        self._clear_match_highlights()
        editor = self.current_editor()
        if editor is not None:
            editor.setFocus()

    def _prompt_search_input_lines(self) -> None:
        """検索欄・置換欄の表示行数をダイアログで尋ねる（実機フィードバックにより追加）。"""
        value = prompt_int(
            self,
            "検索欄の高さ",
            "検索欄・置換欄の表示行数:",
            self.search_panel.input_visible_lines(),
            1,
            30,
        )
        if value is None:
            return
        self.set_search_input_lines(value)

    def set_search_input_lines(self, lines: int) -> None:
        """検索欄・置換欄の表示行数を変える。

        テーマ等と同じく、アプリ全体で共有する設定として扱う（開いている
        全ウィンドウの検索パネルへ即座に反映し、QSettings で次回起動時
        にも復元する）。
        """
        for window in self.open_windows():
            window.search_panel.set_input_visible_lines(lines)
        save_search_input_lines(lines)

    def _on_search_requested(self, query: str) -> None:
        """Enter /「検索」ボタンで検索する（＝利用者が明示的に求めた検索）。

        ここを通った検索だけが、ヒット 0 件のときに音を鳴らす
        （:meth:`_notify_no_match`）。パネルを開いたときの 1 回や、本文の
        編集に追随した検索し直しは :meth:`_run_search` を直接呼ぶので鳴らない。
        """
        self._run_search(query, notify_no_match=True)

    def _run_search(self, query: str, *, notify_no_match: bool = False) -> None:
        """``query`` で全タブを検索し、件数表示とハイライトを更新する。

        検索欄への入力では呼ばれない（インクリメンタルサーチはやめた）。
        呼ばれるのは「利用者が明示的に検索したとき」（Enter /「検索」
        ボタン / パネルを開いたとき / 置換の直前）と、「既に検索した語で
        検索し直すとき」（本文の編集・タブの並べ替えへの追随）だけ。

        ``notify_no_match`` を立てると、1 件も見つからなかったときに音で
        知らせる（引き継ぎ ⑪）。**既定は False**——本文の編集に追随した
        検索し直しでも鳴らすと、打っている最中にずっと鳴り続けてしまう。
        """
        started = time.perf_counter()
        matches = self.search_all_tabs(query)
        self.search_panel.set_matches(matches, query=query)
        self._update_match_highlights()
        elapsed_ms = (time.perf_counter() - started) * 1000

        # 検索し直すのに時間がかかるとき（とても大きなファイル、ありふれた
        # 語で何万件もヒットする場合など）は、本文の編集に追随するのをやめる。
        # そのまま続けると 1 文字打つたびに固まってしまうため。追随しなく
        # なっても、古い結果のまま置換して本文を壊すことは
        # :meth:`_apply_replacement` の確認が防ぐ。検索語を打ち直せば
        # （そのときの所要時間で測り直して）また追随するようになる。
        self._auto_refresh_on_edit = elapsed_ms <= SLOW_SEARCH_REFRESH_MS

        if notify_no_match and not matches:
            self._notify_no_match(query)

    # ------------------------------------------------------------------
    # ヒットが 1 件も無かったことを音で知らせる（引き継ぎ ⑪）
    # ------------------------------------------------------------------
    def _notify_no_match(self, query: str) -> None:
        """検索・置換で 1 件も見つからなかったことを音で知らせる。

        件数欄の「見つかりません」だけでは気づきにくい、という要望への
        対応（引き継ぎ ⑪）。**鳴らさない場合が 2 つある**:

        - 検索語が空のとき。「まだ何も入れていない」だけなので、
          ヒットが無いのは当たり前で、知らせても意味が無い。
        - 設定 (:func:`load_beep_on_no_match`) が OFF のとき。

        鳴らすところは :func:`beep` に切り出してある（テストはそこを
        差し替えて「鳴らそうとしたか」を見る）。
        """
        if not query:
            return
        if not load_beep_on_no_match():
            return
        beep()

    def set_beep_on_no_match(self, enabled: bool) -> None:
        """「ヒットなしのときに音を鳴らす」を切り替える（アプリ全体で共有）。

        テーマ等と同じ扱い（開いている全ウィンドウのメニューの印を揃え、
        QSettings で次回起動時にも復元する）。
        """
        save_beep_on_no_match(enabled)
        for window in self.open_windows():
            window._sync_beep_on_no_match_action_checked()

    def _sync_beep_on_no_match_action_checked(self) -> None:
        """チェック付きメニュー項目を、いまの設定に合わせる。"""
        self.action_beep_on_no_match.setChecked(load_beep_on_no_match())

    def _on_editor_text_changed(self) -> None:
        """どれかのタブの本文が変わった。検索結果を作り直す（少し待ってから）。"""
        if self._suspend_search_refresh or not self.search_panel.isVisible():
            return
        if not self._auto_refresh_on_edit:
            return
        self._search_refresh_timer.start()

    def _on_tab_set_changed(self, *_args) -> None:
        """タブの増減・並べ替え・ウィンドウ間移動があった。

        :attr:`SearchMatch.editor_index` は「このウィンドウの何番目のタブか」
        なので、タブの並びが変わると古い結果は別のタブを指してしまう。
        待たずにその場で検索し直す。

        ただし**前回の検索が重かった**（本文の編集への追随もやめている）
        ときは検索し直さず、結果を捨てて「まだ検索していない」状態に戻す。
        タブを開く・閉じるたびに 1 秒近く固まるのを防ぐため。古い結果を
        残すと別のタブを指してしまうので、残しておくことはしない。
        """
        if self._suspend_search_refresh or not self.search_panel.isVisible():
            return
        if not self._auto_refresh_on_edit:
            self._search_refresh_timer.stop()
            self.search_panel.forget_results()
            self._clear_match_highlights()
            return
        self._refresh_search_results()

    def _refresh_search_results(self) -> None:
        """今の本文・今のタブの並びで検索し直し、件数表示とハイライトを更新する。

        検索し直すのは **最後に実際に検索した語**（``searched_query()``）で
        あって、検索欄の今の内容ではない。打ちかけの語で勝手に全タブを
        検索してしまうと、インクリメンタルサーチをやめた意味が無くなる。
        """
        self._search_refresh_timer.stop()
        if not self.search_panel.isVisible():
            return
        query = self.search_panel.searched_query()
        if query is None:
            return
        self._run_search(query)

    def _update_match_highlights(self) -> None:
        """検索でヒットした箇所を、全タブの本文中にハイライト表示する。"""
        self._apply_match_highlights(
            self.search_panel.matches(), self.search_panel.current_match()
        )

    def _apply_match_highlights(
        self, matches: list[SearchMatch], current: SearchMatch | None
    ) -> None:
        matches_by_editor: dict[int, list[tuple[int, int]]] = {}
        for match in matches:
            matches_by_editor.setdefault(match.editor_index, []).append(
                (match.position, match.length)
            )

        for index, editor in enumerate(self.editors()):
            ranges = matches_by_editor.get(index, [])
            current_range: tuple[int, int] | None = None
            if current is not None and current.editor_index == index:
                current_range = (current.position, current.length)
                if current_range in ranges:
                    ranges = [r for r in ranges if r != current_range]
            # ヒットが極端に多いときはハイライトだけ間引く（件数表示・
            # ジャンプ・置換は全件のまま）。現在指している 1 件は
            # current_range として別に渡すので、上限に関わらず必ず光る。
            if len(ranges) > MAX_HIGHLIGHTED_MATCHES:
                ranges = ranges[:MAX_HIGHLIGHTED_MATCHES]
            editor.set_match_highlights(current_range, ranges)

    def _clear_match_highlights(self) -> None:
        for editor in self.editors():
            editor.set_match_highlights(None, [])

    def search_all_tabs(self, query: str) -> list[SearchMatch]:
        """このウィンドウの全タブを対象に、大小文字を区別せず検索する。

        検索語が改行を含む場合、マッチも複数行にまたがる（EmEditor の
        複数行検索と同様）。そのため行ごとではなく、文書全体を 1 つの
        文字列として扱い、文字位置 (``position``) ベースでマッチを返す。

        返す ``position`` / ``length`` は **Qt の文書内位置（UTF-16 コード単位）**
        で、そのまま ``QTextCursor.setPosition()`` に渡せる。検索そのものは
        Python の文字列で行うため、数え方の違いを ``textsearch`` の関数で
        吸収している（詳しくは ``editor_app/textsearch.py`` を参照）。
        ここでやるのはタブを回して、その結果を :class:`SearchMatch` に
        詰め替えることだけ。
        """
        matches: list[SearchMatch] = []
        for index, editor in enumerate(self.editors()):
            title = self._tab_title(editor)
            text = document_text(editor)
            # 行番号は 1 件ごとに「先頭から数え直す」と、件数が多いときに
            # 本文の大きさ×件数の手間になる（2 万件で数秒）。マッチは前から
            # 順に返ってくるので、数えた場所を覚えておいて続きから足す。
            lines = LineNumbers(text)
            for span in find_matches(text, query):
                matches.append(
                    SearchMatch(
                        editor_index=index,
                        tab_title=title,
                        position=span.position,
                        length=span.length,
                        line=lines.line_at(span.py_position),
                        snippet=line_snippet(
                            text, span.py_position, span.py_length, NEWLINE_GLYPH
                        ),
                    )
                )
        return matches

    def _on_search_match_activated(self, match: SearchMatch) -> None:
        self.jump_to_match(match)
        self._update_match_highlights()

    def jump_to_match(self, match: SearchMatch) -> None:
        """該当タブへ切り替え、マッチした範囲（複数行にまたがってもよい）を
        選択してスクロールする。"""
        editors = self.editors()
        if not (0 <= match.editor_index < len(editors)):
            return
        editor = editors[match.editor_index]
        self.tabs.setCurrentWidget(editor)

        cursor = editor.textCursor()
        cursor.setPosition(match.position)
        cursor.setPosition(
            match.position + match.length, QTextCursor.MoveMode.KeepAnchor
        )
        editor.setTextCursor(cursor)
        editor.ensureCursorVisible()
        center_cursor_vertically(editor)
        editor.setFocus()

    # ------------------------------------------------------------------
    # 機能 7: ウィンドウ内の全タブを横断する検索・置換 (Ctrl+H)
    # ------------------------------------------------------------------
    def _ensure_search_current(self) -> None:
        """検索欄の語でまだ検索していなければ、置換の前に検索しておく。

        検索は明示的な操作でしか走らないので、「検索語を打って、置換語を
        打って、いきなり全置換を押す」という自然な操作では検索結果が空の
        ままになってしまう。置換ボタンも「明示的な操作」の 1 つとして
        扱い、その場で検索してから置換する。
        """
        if self.search_panel.is_query_pending():
            self._run_search(self.search_panel.query())

    def _replace_current_match(self) -> None:
        """検索パネルで現在指している 1 件だけを置換し、次の 1 件へ移る。

        「置換して次へ」の動き（引き継ぎ ⑲ の 1）:

        - まだどれも指していない（Enter で選ばずにいきなり「置換」を
          押した）ときは、**置換せずに 1 件目へ移って見せるだけ**にする。
          もう一度押したら置換する。見えていない所を書き換えないため。
        - 置換したら、検索し直した結果の中で **置換した所より後ろの最初の
          マッチ**を指し、表示もそこへ移す（同じタブに無ければ次のタブ、
          最後まで無ければ先頭へ回る）。:func:`_next_match_index` を参照。

        検索してから本文が変わっていた場合（``_apply_replacement`` が
        False を返した場合）は、何も置換せずに検索し直してその旨を伝える。
        古い位置のまま書き換えると、本文の関係ない場所が壊れてしまうため。
        """
        self._ensure_search_current()
        match = self.search_panel.current_match()
        if match is None:
            # 置換しようにも 1 件も見つかっていない。検索と同じく音で知らせる
            # （引き継ぎ ⑪）。押した側は「置換」なので、黙って何も起きないと
            # 置換したのかどうかも分からない。
            self._notify_no_match(self.search_panel.query())
            return
        if not self.search_panel.has_current_match():
            self._show_first_match_before_replacing(match)
            return
        query = self.search_panel.query()
        replacement = self.search_panel.replace_text()
        self._suspend_search_refresh = True
        try:
            replaced = self._apply_replacement(match, replacement, expected=query)
        finally:
            self._suspend_search_refresh = False
        # 置換すると内容が変わるので検索し直す（残りマッチの位置もずれるため）。
        self._search_refresh_timer.stop()
        self._run_search(query)
        if not replaced:
            self.search_panel.show_stale_notice()
            return
        next_index = _next_match_index(
            self.search_panel.matches(),
            match.editor_index,
            match.position + utf16_length(replacement),
        )
        if next_index is not None:
            self.search_panel.select_match(next_index)

    def _show_first_match_before_replacing(self, first: SearchMatch) -> None:
        """「置換」をいきなり押された。置換せずに 1 件目へ移って見せる（⑲ の 1）。

        結果が古い（検索してから本文が変わり、まだ検索し直していない）と
        1 件目は本文の別の所を指しているので、そのときは検索し直してから
        見せる。見せる所が違っていると、次の「置換」で何が書き換わるのかを
        取り違えるため。
        """
        if not self._match_is_current(first):
            self._search_refresh_timer.stop()
            self._run_search(self.search_panel.query())
        self.search_panel.select_match(0)

    def _match_is_current(self, match: SearchMatch) -> bool:
        """``match`` の位置に、今も検索語があるか（:meth:`_apply_replacement` と同じ照合）。"""
        cursor = self._cursor_for_match(match)
        return cursor is not None and _selection_matches(cursor, self.search_panel.query())

    def _cursor_for_match(self, match: SearchMatch) -> QTextCursor | None:
        """``match`` の範囲を選択したカーソル（本文には当てない複製）。

        ``match`` が今のタブの並びに無い番号を指していたら None。**負の番号も
        弾くこと**（Python の添字では「後ろから数えて何番目」になり、例外に
        ならないまま最後のタブの本文を書き換えてしまう）。
        """
        editors = self.editors()
        if not (0 <= match.editor_index < len(editors)):
            return None
        cursor = editors[match.editor_index].textCursor()
        cursor.setPosition(match.position)
        cursor.setPosition(
            match.position + match.length, QTextCursor.MoveMode.KeepAnchor
        )
        return cursor

    def _make_replace_progress(self, total: int) -> ProgressReporter | None:
        """全置換の進み具合を見せる窓を作る（少量なら None ＝出さない）。

        テストから差し替えられるよう、生成をこのメソッドに切り出してある。
        """
        if total < REPLACE_PROGRESS_MIN_MATCHES:
            return None
        return ProgressReporter(
            self,
            title="全置換",
            label=f"{total} 件を置換しています...",
            total=total,
        )

    def _replace_all_matches(self) -> None:
        """検索語に一致する全件を一括で置換し、置換件数をパネルに表示する。

        1 つのタブ内で複数件を置換しても、そのタブでは Ctrl+Z 一回で
        まとめて元に戻せるように、タブ（エディタ）ごとに
        ``beginEditBlock()``/``endEditBlock()`` で 1 つの Undo 単位にまとめる。

        件数が多い（:data:`REPLACE_PROGRESS_MIN_MATCHES` 以上）ときは、
        :data:`REPLACE_BATCH_SIZE` 件ごとに Qt へ制御を戻しながら進める
        （引き継ぎ ⑨）。こうしないと 2 万件の置換の間ウィンドウが再描画
        されず「応答なし」に見え、やめる手立ても無かった。制御を戻している
        間に本文を打ち替えられないよう、進み具合の窓はアプリ全体をモーダルに
        して出す。**それでもタイマー等は動く**ので、置換の一件ごとの
        「本当にそこに検索語があるか」の確認 (:meth:`_apply_replacement` の
        ``expected``) は、これまでにも増して外してはいけない。

        「中止」が押されたら、**そこまでの置換は残したまま**やめる
        （タブごとに Ctrl+Z 一回で元に戻せる状態は保たれる）。
        """
        self._ensure_search_current()
        query = self.search_panel.query()
        matches = self.search_all_tabs(query)
        if not matches:
            # 置換対象が 1 件も無い。検索と同じく音で知らせる（引き継ぎ ⑪）。
            self._notify_no_match(query)
            return

        replacement = self.search_panel.replace_text()
        editors = self.editors()

        matches_by_editor: dict[int, list[SearchMatch]] = {}
        for match in matches:
            matches_by_editor.setdefault(match.editor_index, []).append(match)

        replaced_count = 0
        canceled = False
        # 置換で本文が変わるたびに検索し直さないよう、この間は止めておく
        # （最後にまとめて 1 回だけ検索し直す）。制御を Qt へ戻すので、
        # 既に動き出しているタイマーも先に止めておくこと（止めないと置換の
        # 途中で全タブ走査が挟まる）。
        self._search_refresh_timer.stop()
        self._suspend_search_refresh = True
        # 外部変更の「再読み込みしますか？」が置換の途中で割り込むと、本文が
        # 丸ごと入れ替わった上に置換を続けることになる。この印を見て、
        # ``file_watch`` 側が確認を先送りする。
        self._long_operation_active = True
        progress = self._make_replace_progress(len(matches))
        try:
            done = 0
            for editor_index, editor_matches in matches_by_editor.items():
                if not (0 <= editor_index < len(editors)):
                    done += len(editor_matches)
                    continue
                editor = editors[editor_index]
                cursor = editor.textCursor()
                cursor.beginEditBlock()
                try:
                    # 同じタブ内で先に置換すると後続マッチの position が
                    # ずれるので、文書の後ろ側 (position が大きい方) から処理する。
                    for match in sorted(
                        editor_matches, key=lambda m: m.position, reverse=True
                    ):
                        if self._apply_replacement(match, replacement, expected=query):
                            replaced_count += 1
                        done += 1
                        if progress is not None and done % REPLACE_BATCH_SIZE == 0:
                            if not progress.advance(done):
                                canceled = True
                                break
                finally:
                    # 途中でやめても Undo の単位は必ず閉じる（開いたままだと
                    # 以降の編集がこの塊に吸い込まれる）。
                    cursor.endEditBlock()
                if canceled:
                    break
        finally:
            if progress is not None:
                progress.close()
            self._long_operation_active = False
            self._suspend_search_refresh = False

        self._search_refresh_timer.stop()
        self._run_search(self.search_panel.query())
        self.search_panel.show_replacement_summary(replaced_count, canceled=canceled)
        if canceled:
            # 中止したときは検索語がまだ本文に残っている。残りがどこかを
            # 見せたいので、_run_search が付けたハイライト（＝検索語）を
            # そのままにしておく。
            return
        # 検索語 (query) はもう本文に無いはずなので、代わりに置換後の文字列を
        # ハイライトして、どこが変わったか一目で分かるようにする。
        self._apply_match_highlights(self.search_all_tabs(replacement), None)

    def _apply_replacement(
        self, match: SearchMatch, replacement: str, *, expected: str | None = None
    ) -> bool:
        """1 件のマッチをカーソル選択→ ``insertText`` で置換する（Undo 可能）。

        ``expected`` を渡すと、置換する直前に「その位置に本当に検索語が
        あるか」を確かめ、違っていれば **何もせずに False を返す**。
        検索してから本文が編集されていたり、タブが並べ替えられていたりすると
        ``match`` の指す位置は別の文字列を指しているので、その状態で
        書き換えると本文の関係ない場所が壊れてしまう。その最後の歯止め。

        置換したら True、位置がずれていて置換しなかったら False。
        """
        cursor = self._cursor_for_match(match)
        if cursor is None:
            return False
        if expected is not None and not _selection_matches(cursor, expected):
            return False
        cursor.insertText(replacement)
        return True
