"""スケルトン段階の最小テスト。

- 全モジュールが import 可能であることを確認
- pydantic / dataclass モデルが必須フィールドで生成可能であることを確認
- `validate_format()` / `normalize()` の振る舞いを確認

Streamlit 依存の components は ScriptRunContext が必要なため、
ここでは import 確認のみ行い、render() の呼び出しは検証しない。
"""

from __future__ import annotations

import importlib
import os
from datetime import date, datetime
from pathlib import Path

import pytest

from src.models import ArchiveResult, CheckResult, HistoryRecord, RestoreResult
from src.services import credential_service, t_number_validator


@pytest.mark.parametrize(
    "module_name",
    [
        "src.app",
        "src.models",
        "src.utils.config",
        "src.utils.constants",
        "src.utils.exceptions",
        "src.utils.logger",
        "src.services.credential_service",
        "src.services.t_number_validator",
        "src.services.history_service",
        "src.services.file_processor",
        "src.services.archive_service",
        "src.components.settings",
        "src.components.t_number_checker",
        "src.components.history_viewer",
        "src.components._view_helpers",
    ],
)
def test_module_importable(module_name: str) -> None:
    """各モジュールが副作用なく import できることを確認する。"""
    assert importlib.import_module(module_name) is not None


def test_check_result_model_constructable() -> None:
    """CheckResult が必須フィールドのみで生成可能であることを確認する。"""
    result = CheckResult(
        t_number="T1234567890123",
        is_valid=True,
        company_name="株式会社サンプル",
        registration_date=date(2023, 10, 1),
        disposal_date=None,
        expire_date=None,
        error_message=None,
        checked_at=datetime(2026, 5, 28, 12, 0, 0),
    )
    assert result.t_number == "T1234567890123"
    assert result.is_valid is True


def test_history_record_model_constructable() -> None:
    """HistoryRecord が必須フィールドのみで生成可能であることを確認する。"""
    record = HistoryRecord(
        id=1,
        checked_at=datetime(2026, 5, 28, 12, 0, 0),
        t_number="T1234567890123",
        is_valid=True,
        company_name="株式会社サンプル",
        error_message=None,
        source_filename=None,
    )
    assert record.id == 1
    assert record.is_valid is True


def test_archive_result_dataclass_constructable() -> None:
    """ArchiveResult が dataclass として生成可能であることを確認する。"""
    result = ArchiveResult(archived_count=10, archive_path=Path("data/archives/sample.csv"))
    assert result.archived_count == 10
    assert result.archive_path.name == "sample.csv"


def test_restore_result_dataclass_constructable() -> None:
    """RestoreResult が dataclass として生成可能であることを確認する。"""
    result = RestoreResult(restored_count=8, skipped_count=2, error_count=0)
    assert result.restored_count == 8
    assert result.skipped_count == 2
    assert result.error_count == 0


def test_validate_format_accepts_valid_t_number() -> None:
    """正規の T番号（T + 数字13桁、チェックデジット正常）は (True, '') を返す。"""
    # T9234567890123 はモジュラス9 チェックデジット正常（奇数位×1/偶数位×2・expected=9）
    ok, msg = t_number_validator.validate_format("T9234567890123")
    assert ok is True
    assert msg == ""


@pytest.mark.parametrize(
    "invalid_value",
    [
        "",
        "invalid",
        "T123",
        "1234567890123",
        "T12345678901234",
        "T123456789012a",
    ],
)
def test_validate_format_rejects_invalid_t_number(invalid_value: str) -> None:
    """不正な値は (False, 非空メッセージ) を返す。"""
    ok, msg = t_number_validator.validate_format(invalid_value)
    assert ok is False
    assert msg != ""


@pytest.mark.parametrize(
    "value_with_newline",
    [
        "T1234567890123\n",
        "T1234567890123\r\n",
    ],
)
def test_validate_format_rejects_trailing_newline(value_with_newline: str) -> None:
    """末尾改行（\\n / \\r\\n）入りの T 番号は拒否する。

    Cross QC ラウンド 1 致命指摘 M1 の回帰テスト。
    `^...$` パターンは Python re の仕様で末尾 `\\n` 直前にもマッチしてしまうため、
    `\\AT\\d{13}\\Z` に変更した修正が後退していないことを保証する。
    """
    ok, msg = t_number_validator.validate_format(value_with_newline)
    assert ok is False
    assert msg != ""


def test_normalize_adds_t_prefix_for_13_digits() -> None:
    """13桁の数字のみの入力には先頭に T を補完する。"""
    assert t_number_validator.normalize("1234567890123") == "T1234567890123"


def test_normalize_strips_whitespace() -> None:
    """前後の空白を除去する。"""
    assert t_number_validator.normalize("  T1234567890123  ") == "T1234567890123"


def test_get_api_id_returns_keyring_value_when_available(mocker) -> None:  # type: ignore[no-untyped-def]
    """keyring に値があれば keyring 値を返す（環境変数より優先）。"""
    mocker.patch("keyring.get_password", return_value="T_KEYRING_VALUE")
    mocker.patch.dict(os.environ, {"NTA_API_ID": "T_ENV_VALUE"})
    assert credential_service.get_api_id() == "T_KEYRING_VALUE"


def test_get_api_id_falls_back_to_env_when_keyring_empty(mocker) -> None:  # type: ignore[no-untyped-def]
    """keyring が None なら環境変数 NTA_API_ID を返す。"""
    mocker.patch("keyring.get_password", return_value=None)
    mocker.patch.dict(os.environ, {"NTA_API_ID": "T_ENV_VALUE"})
    assert credential_service.get_api_id() == "T_ENV_VALUE"


def test_get_api_id_returns_none_when_both_empty(mocker) -> None:  # type: ignore[no-untyped-def]
    """keyring が None かつ環境変数も未設定なら None を返す。"""
    mocker.patch("keyring.get_password", return_value=None)
    mocker.patch.dict(os.environ, {}, clear=True)
    assert credential_service.get_api_id() is None


def test_get_api_id_keyring_error_falls_back_to_env(mocker) -> None:  # type: ignore[no-untyped-def]
    """keyring が KeyringError でも環境変数 NTA_API_ID にフォールバックする。

    ADR-0001 の「CI/Docker で keyring バックエンド不在でも環境変数経由で動作する」保証。
    """
    import keyring.errors

    mocker.patch("keyring.get_password", side_effect=keyring.errors.KeyringError("no backend"))
    mocker.patch.dict(os.environ, {"NTA_API_ID": "T9999999999999"}, clear=False)
    assert credential_service.get_api_id() == "T9999999999999"


def test_get_api_id_keyring_error_no_env_returns_none(mocker) -> None:  # type: ignore[no-untyped-def]
    """keyring が KeyringError かつ環境変数も無い場合は None を返す。"""
    import keyring.errors

    mocker.patch("keyring.get_password", side_effect=keyring.errors.KeyringError("no backend"))
    mocker.patch.dict(os.environ, {}, clear=True)
    assert credential_service.get_api_id() is None


# validate_api_id のスケルトン契約テストは Step 1 本実装で撤去した。
# 本実装版の成功/失敗テストは tests/test_services.py に移設済み
# （test_validate_api_id_success / _invalid_key / _timeout）。
