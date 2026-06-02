"""T 番号チェック画面コンポーネント。

詳細設計書 §2.3 と画面フロー図 §3.1 に従う。単票入力 / ファイル一括の 2 モードを
提供し、照合基準日（当日 or 日付指定）を選んで国税庁 API へ照会する。結果は色付き
DataFrame で表示し、各件を履歴に記録する。
"""

from __future__ import annotations

from datetime import date

import streamlit as st

from src.components import _view_helpers
from src.models import CheckResult
from src.services import credential_service, file_processor, history_service, t_number_validator
from src.utils.constants import DISCLAIMER_TEXT
from src.utils.exceptions import (
    ApiError,
    FileProcessError,
    InvalidApiKeyError,
    MaintenanceError,
    RateLimitError,
    TooManyItemsError,
)


def render() -> None:
    """T 番号チェック画面全体を描画する。"""
    st.header("T番号チェック")

    api_id = credential_service.get_api_id()
    if api_id is None:
        st.error(
            "Application ID が未設定のため、チェックを実行できません。"
            "サイドバーの「設定」画面で Application ID を登録してください。"
        )
        return

    # 照合基準日は単票/一括で共通のため、タブの外（上部）にカードとして配置する。
    with st.container(border=True):
        reference_date = _render_date_selector()

    tab_single, tab_batch = st.tabs(["単票入力", "ファイル一括"])
    with tab_single:
        with st.container(border=True):
            _render_single_input(api_id, reference_date)
        # rerun・タブ切替後も直近の単票結果を復元表示する（画面フロー図 §5 single_result）。
        single_result = st.session_state.get("single_result")
        if single_result is not None:
            with st.container(border=True):
                _render_results([single_result], key_prefix="single")
    with tab_batch:
        with st.container(border=True):
            _render_file_upload(api_id, reference_date)
        # rerun・タブ切替後も直近の一括結果を復元表示する（画面フロー図 §5 batch_results）。
        batch_results = st.session_state.get("batch_results")
        if batch_results:
            with st.container(border=True):
                _render_results(batch_results, key_prefix="batch")


def _render_date_selector() -> date | None:
    """照合基準日の選択 UI を描画し、単日の照合基準日を返す（当日は `None`）。

    画面フロー図 §3.1 に従い「当日で照合する」チェックを既定 ON とする。チェックを
    外すと開始日（必須）・終了日（省略可）を表示する。日付範囲指定（複数日照合）は
    MVP の本実装ではサポート対象外とし、開始日単日のみを採用する（複数日対応は
    Phase 4 以降の検討事項。終了日入力時は範囲妥当性のみ検証し開始日を採用）。

    Returns:
        照合基準日（`None` = 当日照合）。
    """
    st.subheader("📅 照合基準日")
    use_today = st.checkbox("当日で照合する", value=True, key="use_today")
    if use_today:
        return None

    col_from, col_to = st.columns(2)
    with col_from:
        date_from = st.date_input("開始日", value=None, max_value=date.today(), key="ref_date_from")
    with col_to:
        date_to = st.date_input(
            "終了日（省略可）", value=None, max_value=date.today(), key="ref_date_to"
        )

    if date_from is None:
        st.info(
            "照合する日付を選んでください（当日で照合する場合は上のチェックを入れてください）。"
        )
        return None

    is_valid, msg = _view_helpers.validate_date_range(date_from, date_to)
    if not is_valid:
        st.error(msg)
        return None
    return date_from


def _render_single_input(api_id: str, reference_date: date | None) -> None:
    """手動単票入力モードの UI を描画する。"""
    t_number_input = st.text_input(
        "T番号を入力", placeholder="T1234567890123", key="single_t_number_input"
    )
    if st.button("チェック実行", type="primary", key="single_check_button"):
        _execute_single_check(t_number_input, api_id, reference_date)


def _execute_single_check(t_number_input: str, api_id: str, reference_date: date | None) -> None:
    """単票チェックを実行し、結果を履歴に記録して表示する。"""
    normalized = t_number_validator.normalize(t_number_input)
    is_valid, msg = t_number_validator.validate_format(normalized)
    if not is_valid:
        st.error(msg)
        return

    # 再実行前に前回結果をクリアする。API 例外時に旧結果が残って誤認させないため
    # （画面フロー図 §5 N4 対応）。
    st.session_state["single_result"] = None

    try:
        result = _run_with_error_handling(
            lambda: t_number_validator.check_single(normalized, api_id, reference_date)
        )
    except _HandledApiError:
        return
    if result is None:
        return

    history_service.record(result)
    # 画面フロー図 §5: 結果を session_state に保存し、render() 側で復元表示する。
    st.session_state["single_result"] = result


def _render_file_upload(api_id: str, reference_date: date | None) -> None:
    """ファイル一括処理モードの UI を描画する。"""
    uploaded_file = st.file_uploader(
        "Excel / CSV ファイルをアップロード", type=["xlsx", "csv"], key="batch_file"
    )
    if uploaded_file is None:
        # アップロード解除時はキャッシュをクリアし、古い DataFrame を残さない。
        st.session_state["uploaded_df"] = None
        st.session_state["uploaded_sheet_names"] = []
        st.session_state["uploaded_filename"] = None
        return

    df = _load_uploaded_file_cached(uploaded_file)
    if df is None:
        return
    sheet_names = st.session_state["uploaded_sheet_names"]

    if sheet_names:
        st.caption(f"シート: {', '.join(sheet_names)}（先頭シートを使用します）")

    has_header = st.checkbox("1行目は見出し（ヘッダー）", value=False, key="batch_has_header")
    column = _select_column(df, has_header)
    if column is None:
        return

    if st.button("一括チェック実行", type="primary", key="batch_check_button"):
        source_filename = st.session_state.get("uploaded_filename") or uploaded_file.name
        _execute_batch_check(df, column, has_header, source_filename, api_id, reference_date)


def _load_uploaded_file_cached(uploaded_file):  # type: ignore[no-untyped-def]
    """アップロードファイルを session_state にキャッシュしつつ DataFrame を返す。

    同一ファイル名が既にキャッシュ済みなら再パースせず session_state の DataFrame を返す
    （画面フロー図 §5: uploaded_df / uploaded_sheet_names / uploaded_filename）。読み込み
    失敗時はエラー表示して `None` を返す。
    """
    if st.session_state.get("uploaded_filename") == uploaded_file.name:
        cached = st.session_state.get("uploaded_df")
        if cached is not None:
            return cached

    try:
        df, sheet_names = file_processor.load_file(uploaded_file)
    except FileProcessError as exc:
        st.error(str(exc))
        st.session_state["uploaded_df"] = None
        st.session_state["uploaded_sheet_names"] = []
        st.session_state["uploaded_filename"] = None
        return None

    st.session_state["uploaded_df"] = df
    st.session_state["uploaded_sheet_names"] = sheet_names
    st.session_state["uploaded_filename"] = uploaded_file.name
    return df


def _select_column(df, has_header: bool) -> str | None:  # type: ignore[no-untyped-def]
    """T 番号が入っている列を選ぶ selectbox を描画し、選択値を返す。"""
    if df.shape[1] == 0:
        st.error("ファイルに列が見つかりませんでした。")
        return None
    if has_header:
        header = [str(c) for c in df.iloc[0].tolist()]
        return st.selectbox("T番号の列を選んでください", header, key="batch_column")
    # ヘッダーなし: 0 始まりの列番号を選ばせる（A/B/C 風ラベルで案内）
    options = list(range(df.shape[1]))
    selected = st.selectbox(
        "T番号の列を選んでください",
        options,
        format_func=lambda i: f"{chr(ord('A') + i) if i < 26 else i + 1}列目",
        key="batch_column",
    )
    return str(selected)


def _execute_batch_check(
    df,  # type: ignore[no-untyped-def]
    column: str,
    has_header: bool,
    source_filename: str,
    api_id: str,
    reference_date: date | None,
) -> None:
    """ファイル一括チェックを実行し、結果を履歴に記録して表示する。"""
    try:
        t_numbers = file_processor.extract_t_numbers(df, column, has_header)
    except TooManyItemsError as exc:
        st.error(str(exc))
        return
    except FileProcessError as exc:
        st.error(str(exc))
        return

    if not t_numbers:
        st.warning("選んだ列に T番号が見つかりませんでした。列の選択をご確認ください。")
        return

    # 再実行に先立ち前回の一括結果をクリアする。中断時は _render_partial_results が
    # その rerun 内で結果を表示するため、render() 側の復元表示と二重描画させない。
    st.session_state["batch_results"] = []

    progress_bar = st.progress(0.0, text=f"{len(t_numbers)}件を照合中…")

    def _on_progress(current: int, total: int) -> None:
        fraction = current / total if total else 1.0
        progress_bar.progress(fraction, text=f"照合中… {current}/{total} グループ完了")

    results = _run_batch_with_error_handling(
        t_numbers, api_id, reference_date, _on_progress, source_filename
    )
    progress_bar.empty()
    if results is None:
        return

    for result in results:
        history_service.record(result, source_filename=source_filename)
    # 画面フロー図 §5: 一括結果を session_state に保存し、render() 側で復元表示する。
    st.session_state["batch_results"] = results


class _HandledApiError(Exception):
    """API 例外を UI 表示済みであることを呼び出し元へ伝える内部マーカー。"""


def _run_with_error_handling(call):  # type: ignore[no-untyped-def]
    """単票チェック呼び出しを実行し、API 例外をユーザー向けに表示する。

    例外を表示した場合は `_HandledApiError` を送出して呼び出し元の後続処理を止める。
    """
    try:
        return call()
    except RateLimitError:
        st.warning(
            "国税庁サーバーが混雑しています。数分ほど時間をおいてから、"
            "もう一度「チェック実行」を押してください。"
        )
    except InvalidApiKeyError:
        st.error(
            "Application ID が正しくないか、利用が停止されています。"
            "サイドバーの「設定」画面で登録内容をご確認ください。"
        )
    except MaintenanceError:
        st.warning("国税庁サーバーがメンテナンス中です。時間をおいてから再度お試しください。")
    except ApiError:
        st.error("照合中にエラーが発生しました。時間をおいて再度お試しください。")
    raise _HandledApiError


def _run_batch_with_error_handling(  # type: ignore[no-untyped-def]
    t_numbers, api_id, reference_date, on_progress, source_filename=None
):
    """一括チェックを実行し、API 例外をユーザー向けに表示する。

    `processed_results` を持つ例外（レート制限・キー無効・メンテ）では、中断時点まで
    処理済みの結果を履歴に保存（`source_filename` 付き）したうえで表示する（データ保全）。
    例外クラスは ApiError をサブクラス（RateLimit / InvalidApiKey / Maintenance）→基底の
    順で捕捉するため、より具体的なメッセージが優先される。表示まで終えたら `None` を返して
    呼び出し元の通常フローを止める。
    """
    try:
        return t_number_validator.check_batch(
            t_numbers, api_id, reference_date, progress_callback=on_progress
        )
    except RateLimitError as exc:
        _record_partial(exc.processed_results, source_filename)
        st.warning(
            "国税庁サーバーが混雑しているため、途中で中断しました。"
            f"処理済み {len(exc.processed_results)}件 ／ 未処理 "
            f"{len(t_numbers) - len(exc.processed_results)}件。"
            "数分ほど時間をおいてから、もう一度実行してください。"
        )
        _render_partial_results(exc.processed_results)
    except InvalidApiKeyError as exc:
        _record_partial(exc.processed_results, source_filename)
        st.error(
            "Application ID が正しくないか、利用が停止されています。"
            "サイドバーの「設定」画面で登録内容をご確認ください。"
        )
        _render_partial_results(exc.processed_results)
    except MaintenanceError as exc:
        _record_partial(exc.processed_results, source_filename)
        st.warning(
            "国税庁サーバーがメンテナンス中のため、途中で中断しました。"
            "時間をおいてから再度お試しください。"
        )
        _render_partial_results(exc.processed_results)
    except ApiError:
        st.error("照合中にエラーが発生しました。時間をおいて再度お試しください。")
    return None


def _render_partial_results(results: list[CheckResult]) -> None:
    """中断時点までの処理済み結果を「保存済み」と明示して表示する（データ保全 UX）。

    処理済みが 0 件の場合は何も表示しない。RateLimit / InvalidApiKey / Maintenance の
    いずれの中断でも対称に呼び、ユーザーが「何件が履歴に保存されたか」を確認できるようにする。
    """
    if not results:
        return
    st.info(f"中断前に {len(results)} 件は履歴に保存済みです。")
    _render_results(results, key_prefix="batch")


def _record_partial(results: list[CheckResult], source_filename: str | None = None) -> None:
    """中断時点までの処理済み結果を履歴に保存する（データ保全）。

    Args:
        results: 中断時点までに処理済みの結果。
        source_filename: アップロード元ファイル名。履歴「元ファイル」列に残す。
    """
    for result in results:
        history_service.record(result, source_filename=source_filename)


def _render_results(results: list[CheckResult], key_prefix: str = "single") -> None:
    """チェック結果を色付き DataFrame で表示し、ダウンロードボタンを提供する。

    Args:
        results: 表示対象のチェック結果リスト。
        key_prefix: ウィジェットキーの接頭辞。単票（single）と一括（batch）の結果が
            同一 rerun で同時にレンダリングされても DuplicateWidgetID を避けるため分離する。
    """
    if not results:
        st.info("チェック結果がありません。")
        return

    valid_count = sum(1 for r in results if r.is_valid)
    error_count = sum(1 for r in results if r.error_message)
    invalid_count = len(results) - valid_count - error_count

    col_valid, col_invalid, col_error = st.columns(3)
    col_valid.metric("有効", valid_count)
    col_invalid.metric("無効", invalid_count)
    col_error.metric("エラー", error_count)

    df = _view_helpers.results_to_dataframe(results)
    styled = df.style.apply(_view_helpers.row_background, axis=1)
    st.dataframe(styled, use_container_width=True)

    csv_bytes = _view_helpers.append_disclaimer_to_csv(df.to_csv(index=False).encode("utf-8-sig"))
    st.download_button(
        "結果をCSVでダウンロード",
        data=csv_bytes,
        file_name="t_number_check_result.csv",
        mime="text/csv",
        key=f"{key_prefix}_result_download_button",
    )

    st.caption(DISCLAIMER_TEXT)
