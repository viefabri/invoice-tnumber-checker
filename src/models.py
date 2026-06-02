"""データモデル定義モジュール。

Pydantic モデルは外部入力バリデーション用途、dataclass はサービス内戻り値用途として
使い分ける。詳細設計書 §3 に従う。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

from pydantic import BaseModel, Field

# --- 外部APIレスポンス / SQLite 行の表現（Pydantic） ---


class CheckResult(BaseModel):
    """T番号チェック1件の結果。"""

    t_number: str
    is_valid: bool
    reference_date: date | None = None  # 照合基準日（None=当日照合）
    company_name: str | None = None
    registration_date: date | None = None
    disposal_date: date | None = None
    expire_date: date | None = None
    error_message: str | None = None
    checked_at: datetime = Field(default_factory=datetime.utcnow)


class HistoryRecord(BaseModel):
    """SQLite history テーブル1行の表現。"""

    id: int
    checked_at: datetime
    t_number: str
    reference_date: date | None = None  # 照合基準日（None=当日照合）
    is_valid: bool
    company_name: str | None = None
    error_message: str | None = None
    source_filename: str | None = None


# --- サービス層の戻り値（dataclass） ---


@dataclass
class ArchiveResult:
    """archive_service.archive() の戻り値。"""

    archived_count: int
    archive_path: Path


@dataclass
class RestoreResult:
    """archive_service.restore_from_csv() の戻り値。"""

    restored_count: int
    skipped_count: int
    error_count: int
