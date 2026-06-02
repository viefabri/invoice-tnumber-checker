"""プロジェクト共通のカスタム例外クラス。

詳細設計書 §5「エラーハンドリング戦略」末尾を参照。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from src.models import CheckResult


class ConfigError(Exception):
    """設定関連エラー。"""


class FileProcessError(Exception):
    """ファイル読み込み失敗。"""


class TooManyItemsError(Exception):
    """500件超過。"""


class ApiError(Exception):
    """国税庁 API 呼び出し失敗の基底例外。

    一括処理中に発生した場合は処理済み結果を呼び出し元に通知できるよう、
    `processed_results` 属性に中断時点までの `CheckResult` リストを格納する。
    また CSV エラー応答（§1.5）由来のエラーコードを `api_code` に保持する。
    詳細設計書 / API_specification.md §1.5・§1.7 に対応。
    """

    def __init__(
        self,
        message: str,
        processed_results: list[CheckResult] | None = None,
        api_code: str | None = None,
    ) -> None:
        super().__init__(message)
        self.processed_results: list[CheckResult] = processed_results or []
        self.api_code: str | None = api_code


class InvalidApiKeyError(ApiError):
    """APIキー無効（401/403）。"""


class RateLimitError(ApiError):
    """レート制限（429等）。"""


class MaintenanceError(ApiError):
    """メンテナンス中（503等）。"""


class RestoreError(Exception):
    """アーカイブ復元失敗（形式不正等）。"""
