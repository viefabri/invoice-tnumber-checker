"""履歴確認画面コンポーネント。

詳細設計書 §2.3（history_viewer）と画面フロー図 §4.1 に従う。期間・T番号での
絞り込み、CSV エクスポート（UTF-8 BOM）、古い履歴のアーカイブと復元を提供する。
"""

from __future__ import annotations

import sqlite3
from datetime import date, timedelta
from pathlib import Path
from tempfile import NamedTemporaryFile

import streamlit as st

from src.components import _view_helpers
from src.models import HistoryRecord
from src.services import archive_service, history_service
from src.utils.exceptions import RestoreError

_ARCHIVE_DEFAULT_LOOKBACK_DAYS = 365
_RECORD_COUNT_WARN_THRESHOLD = 10_000


def render() -> None:
    """履歴確認画面全体を描画する。"""
    st.header("チェック履歴")
    with st.container(border=True):
        records = _render_filter_form()
    with st.container(border=True):
        _render_history_table(records)
    with st.container(border=True):
        _render_archive_section()


def _render_filter_form() -> list[HistoryRecord]:
    """期間フィルタ・T番号検索フォームを描画し、絞り込み結果を返す。"""
    st.subheader("絞り込み")
    col_from, col_to = st.columns(2)
    with col_from:
        start_date = st.date_input("開始日", value=None, key="history_start_date")
    with col_to:
        end_date = st.date_input("終了日", value=None, key="history_end_date")
    t_number = st.text_input("T番号で検索（部分一致）", key="history_t_number")

    if start_date and end_date and end_date < start_date:
        st.error("終了日は開始日より後の日付を選んでください。")
        return []

    return history_service.get_records(
        start_date=start_date or None,
        end_date=end_date or None,
        t_number=t_number or None,
    )


def _render_history_table(records: list[HistoryRecord]) -> None:
    """履歴一覧テーブルを描画し、CSV エクスポートボタンを提供する。

    Args:
        records: 表示対象の履歴レコードリスト。
    """
    st.subheader("履歴一覧")
    if not records:
        st.info("該当する履歴がありません。")
        return

    st.metric("該当件数", f"{len(records):,}件")
    df = _view_helpers.history_to_dataframe(records)
    st.dataframe(df, use_container_width=True)
    st.caption(
        "※「照合基準日」はチェック時にユーザーが指定した日付です（省略時は当日）。"
        "実際の照合は国税庁APIの仕様上、当日の登録情報をもとに行われます。"
    )

    csv_bytes = _view_helpers.append_disclaimer_to_csv(history_service.export_csv(records))
    st.download_button(
        "絞り込んだ履歴をCSVでダウンロード",
        data=csv_bytes,
        file_name="check_history.csv",
        mime="text/csv",
        key="history_download_button",
    )


def _render_archive_section() -> None:
    """アーカイブ状況表示・実行・復元の各 UI をまとめて描画する。"""
    st.subheader("古い履歴をまとめて保存・整理する")
    _render_archive_status()
    st.divider()
    _render_archive_form()
    st.divider()
    _render_archive_restore()


def _render_archive_status() -> None:
    """現在の履歴件数と直近のアーカイブ情報を表示する。"""
    count = archive_service.get_current_record_count()
    st.metric("現在の履歴件数", f"{count:,}件")
    if count >= _RECORD_COUNT_WARN_THRESHOLD:
        st.warning("件数が多くなっています。定期的な整理（アーカイブ）をおすすめします。")

    last_file, last_count = archive_service.get_last_archive_info()
    if last_file:
        st.caption(f"最後に整理したファイル: {last_file}（{last_count}件）")

    archives = archive_service.list_archives()
    if archives:
        with st.expander("これまでに整理したファイルを確認する"):
            for path in archives:
                st.text(f"・ {path.name}")


def _render_archive_form() -> None:
    """アーカイブ実行フォーム（基準日選択 + 確認ダイアログ）を描画する。"""
    default_before = date.today() - timedelta(days=_ARCHIVE_DEFAULT_LOOKBACK_DAYS)
    before_date = st.date_input(
        "この日付より前のデータを整理します", value=default_before, key="archive_before_date"
    )
    st.caption("整理したデータは CSV ファイルに保存され、いつでも元に戻せます。")

    if st.button("まとめて保存・整理する", key="archive_execute_button"):
        st.session_state["archive_confirm_pending"] = True

    if st.session_state.get("archive_confirm_pending"):
        _render_archive_confirm(before_date)


def _render_archive_confirm(before_date: date) -> None:
    """アーカイブ実行前の確認ダイアログを描画する。"""
    st.warning(
        f"{before_date.strftime('%Y年%m月%d日')}より前の履歴を CSV に保存して"
        "一覧から取り除きます。よろしいですか？"
    )
    col_yes, col_no = st.columns(2)
    with col_yes:
        if st.button("はい、整理します", type="primary", key="archive_confirm_yes"):
            _execute_archive(before_date)
    with col_no:
        if st.button("キャンセル", key="archive_confirm_no"):
            st.session_state["archive_confirm_pending"] = False


def _execute_archive(before_date: date) -> None:
    """アーカイブを実行し、結果を表示する。"""
    st.session_state["archive_confirm_pending"] = False
    try:
        result = archive_service.archive(before_date)
    except (OSError, sqlite3.Error):
        # CSV 書き込み失敗（OSError）に加え、DB ロック・書き込み不能（sqlite3.OperationalError
        # など sqlite3.Error 系）も捕捉し、トレースバックの露出を防いで平易な日本語で案内する。
        st.error(
            "整理（アーカイブ）に失敗しました。保存先のディスク容量や権限、"
            "他のアプリで履歴ファイルを開いていないかをご確認ください。"
        )
        return
    st.success(
        f"{result.archived_count}件を整理しました：{result.archive_path.name} に保存しました。"
    )


def _render_archive_restore() -> None:
    """整理済み CSV を履歴に復元する UI を描画する。"""
    st.subheader("整理済みデータを元に戻す")
    uploaded = st.file_uploader("整理済みのCSVファイルを選択", type=["csv"], key="restore_file")
    if uploaded is None:
        return
    if st.button("履歴に戻す", key="restore_button"):
        _execute_restore(uploaded)


def _execute_restore(uploaded_file) -> None:  # type: ignore[no-untyped-def]
    """アップロードされた CSV を一時ファイル経由で履歴に復元する。"""
    tmp_path: Path | None = None
    try:
        with NamedTemporaryFile(delete=False, suffix=".csv") as tmp:
            tmp.write(uploaded_file.getvalue())
            tmp_path = Path(tmp.name)
        result = archive_service.restore_from_csv(tmp_path)
        st.success(
            f"{result.restored_count}件を履歴に戻しました"
            f"（すでに存在する {result.skipped_count}件はスキップ"
            f"／読み込めなかった {result.error_count}件）。"
        )
    except (RestoreError, OSError, UnicodeDecodeError):
        st.error(
            "ファイルを読み込めませんでした。このツールで整理した CSV ファイルを選んでください。"
        )
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
