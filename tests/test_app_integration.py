"""Streamlit `AppTest` によるコンポーネント統合テスト。

`streamlit.testing.v1.AppTest` で `app.py` を実行し、UI 操作後の session_state と
描画要素を検証する。外部依存（keyring / 国税庁 API / SQLite）は monkeypatch で
差し替え、純粋に UI 結線（特に BUG-1 の session_state 永続化）を回帰検証する。
"""

from __future__ import annotations

from datetime import datetime
from unittest.mock import MagicMock

import pytest
from streamlit.testing.v1 import AppTest

from src.models import CheckResult
from src.utils.exceptions import ApiError

_APP_PATH = "src/app.py"


def _fake_result(t_number: str = "T9234567890123") -> CheckResult:
    return CheckResult(
        t_number=t_number,
        is_valid=True,
        company_name="テスト社",
        registration_date=None,
        disposal_date=None,
        expire_date=None,
        error_message=None,
        checked_at=datetime(2026, 5, 30, 10, 0, 0),
        reference_date=None,
    )


@pytest.fixture
def _stub_dependencies(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:  # type: ignore[no-untyped-def]
    """API / keyring / DB / DB ロケーション警告を副作用なしに差し替える。"""
    monkeypatch.setattr("src.utils.config.get_db_path", lambda: tmp_path / "history.db")
    monkeypatch.setattr("src.utils.config.get_archive_dir", lambda: tmp_path / "archives")
    monkeypatch.setattr("src.utils.config.check_db_location", lambda path: None)
    monkeypatch.setattr("src.services.credential_service.get_api_id", lambda: "DUMMY_API_ID")
    monkeypatch.setattr(
        "src.services.t_number_validator.check_single",
        lambda t_number, api_id, reference_date=None: _fake_result(t_number),
    )
    monkeypatch.setattr(
        "src.services.history_service.record",
        lambda result, source_filename=None: None,
    )


def test_single_result_persists_across_tab_switch(_stub_dependencies: None) -> None:
    """BUG-1 回帰: 単票チェック結果がページ切替後も session_state に残り再表示される。"""
    at = AppTest.from_file(_APP_PATH).run()
    assert not at.exception

    # 単票チェックを実行（先頭タブが単票入力）
    at.text_input(key="single_t_number_input").set_value("T9234567890123").run()
    at.button(key="single_check_button").click().run()
    assert not at.exception
    assert at.session_state["single_result"] is not None

    # 履歴確認ページへ切り替え → T番号チェックへ戻る
    at.sidebar.radio(key="current_page").set_value("履歴確認").run()
    assert not at.exception
    at.sidebar.radio(key="current_page").set_value("T番号チェック").run()
    assert not at.exception

    # 結果が消えず session_state に保持されている（render() が復元表示する）
    assert at.session_state["single_result"] is not None
    assert at.session_state["single_result"].t_number == "T9234567890123"


def test_three_pages_render_without_exception(_stub_dependencies: None) -> None:
    """3 画面（T番号チェック / 履歴確認 / 設定）が例外なくレンダリングされる（スモーク）。"""
    at = AppTest.from_file(_APP_PATH).run()
    for page in ("T番号チェック", "履歴確認", "設定"):
        at.sidebar.radio(key="current_page").set_value(page).run()
        assert not at.exception, f"page={page} で例外発生"


def test_single_result_cleared_on_api_error_after_success(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """N4 回帰: 単票チェック後に再度チェックして API エラーになったとき前回成功結果が残らない。

    C-4（`_execute_single_check` の実行直前クリア）の主目的を AppTest で直接検証する。
    clear 行を除去すると step-2 の assert が失敗する強さを持つ。

    シナリオ:
        1. 1回目チェック → 成功 → single_result に結果が入る
        2. 2回目チェック → ApiError → single_result が None になる（前回結果が残らない）
    """
    # --- stub 基盤（_stub_dependencies と同等だが check_single だけ差し替える） ---
    monkeypatch.setattr("src.utils.config.get_db_path", lambda: tmp_path / "history.db")
    monkeypatch.setattr("src.utils.config.get_archive_dir", lambda: tmp_path / "archives")
    monkeypatch.setattr("src.utils.config.check_db_location", lambda path: None)
    monkeypatch.setattr("src.services.credential_service.get_api_id", lambda: "DUMMY_API_ID")
    monkeypatch.setattr(
        "src.services.history_service.record",
        lambda result, source_filename=None: None,
    )

    # 1回目: 成功 / 2回目以降: ApiError を送出するよう call_count で切り替える
    check_mock = MagicMock(side_effect=[_fake_result("T9234567890123"), ApiError("server error")])
    monkeypatch.setattr("src.services.t_number_validator.check_single", check_mock)

    at = AppTest.from_file(_APP_PATH).run()
    assert not at.exception

    # step-1: 1回目チェック → 成功 → single_result に結果が入る
    at.text_input(key="single_t_number_input").set_value("T9234567890123").run()
    at.button(key="single_check_button").click().run()
    assert not at.exception
    assert at.session_state["single_result"] is not None, (
        "1回目チェック成功後に single_result が None（成功結果が保存されていない）"
    )

    # step-2: 2回目チェック → ApiError → single_result は None になるべき
    # （C-4 の実行直前クリアがなければ前回成功結果が残り、この assert が失敗する）
    at.button(key="single_check_button").click().run()
    assert not at.exception
    assert at.session_state["single_result"] is None, (
        "ApiError 後も single_result に前回成功結果が残存している（N4 クリア未実施）"
    )
