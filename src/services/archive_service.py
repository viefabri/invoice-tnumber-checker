"""履歴アーカイブ／復元サービス。

詳細設計書 §2.7 / DB_schema.md §6 に従う。
ファイル命名規則は `archive_YYYYMMDD_HHMMSS.csv`。
"""

from __future__ import annotations

import csv
import sqlite3
from datetime import date, datetime
from pathlib import Path

from src.models import ArchiveResult, RestoreResult
from src.services.history_service import _connect
from src.utils import config

# アーカイブ CSV のカラム順。
# DB_schema.md §6.3 の `SELECT *`（= v1.1 で追加された reference_date を含む全列）に
# 合わせ、アーカイブ → 復元のラウンドトリップで reference_date が失われないようにする。
# §6.2 の明示列挙は v1.1 以前の名残で reference_date を欠くため、ここでは §6.3 を正とする。
_ARCHIVE_COLUMNS = [
    "id",
    "checked_at",
    "t_number",
    "reference_date",
    "is_valid",
    "company_name",
    "error_message",
    "source_filename",
]


def archive(before_date: date) -> ArchiveResult:
    """指定日より前のレコードを CSV に書き出し、SQLite から削除する。

    CSV 書き出し → DELETE を 1 トランザクションで実行し、書き出し失敗時は
    DB を変更しない（DB_schema.md §6.3）。

    Args:
        before_date: アーカイブ基準日（この日付より前のレコードを対象）。

    Returns:
        アーカイブ結果（件数 + 生成された CSV のパス）。
    """
    threshold = before_date.isoformat()
    archive_dir = config.get_archive_dir()
    archive_dir.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    archive_path = archive_dir / f"archive_{timestamp}.csv"

    with _connect() as conn:
        conn.execute("BEGIN")
        try:
            rows = conn.execute(
                "SELECT id, checked_at, t_number, reference_date, is_valid, "
                "company_name, error_message, source_filename "
                "FROM check_history WHERE checked_at < ? ORDER BY checked_at ASC",
                (threshold,),
            ).fetchall()
            _write_archive_csv(rows, archive_path)
            conn.execute("DELETE FROM check_history WHERE checked_at < ?", (threshold,))
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            archive_path.unlink(missing_ok=True)
            raise

    return ArchiveResult(archived_count=len(rows), archive_path=archive_path)


def _write_archive_csv(rows: list[sqlite3.Row], archive_path: Path) -> None:
    """SELECT 結果を BOM 付き UTF-8 CSV に書き出す。"""
    with archive_path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(_ARCHIVE_COLUMNS)
        for row in rows:
            writer.writerow([row[col] for col in _ARCHIVE_COLUMNS])


def restore_from_csv(csv_path: Path) -> RestoreResult:
    """アーカイブ CSV ファイルから SQLite にレコードを復元する。

    重複判定: `(checked_at, t_number)` が既存と一致する行はスキップ。
    パース不能な行は `error_count` にカウントし、復元を継続する。

    Args:
        csv_path: 復元対象の CSV ファイルパス。

    Returns:
        復元結果（成功件数 / スキップ件数 / エラー件数）。
    """
    restored = 0
    skipped = 0
    errors = 0

    with _connect() as conn:
        existing = {
            (row["checked_at"], row["t_number"])
            for row in conn.execute("SELECT checked_at, t_number FROM check_history")
        }

        with csv_path.open("r", encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f)
            for raw in reader:
                try:
                    checked_at = raw["checked_at"]
                    t_number = raw["t_number"]
                    if not checked_at or not t_number:
                        raise ValueError("checked_at / t_number is empty")
                    is_valid = int(raw["is_valid"])
                except (KeyError, ValueError, TypeError):
                    errors += 1
                    continue

                key = (checked_at, t_number)
                if key in existing:
                    skipped += 1
                    continue

                conn.execute(
                    """
                    INSERT INTO check_history
                        (checked_at, t_number, reference_date, is_valid,
                         company_name, error_message, source_filename)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        checked_at,
                        t_number,
                        raw.get("reference_date") or None,
                        is_valid,
                        raw.get("company_name") or None,
                        raw.get("error_message") or None,
                        raw.get("source_filename") or None,
                    ),
                )
                existing.add(key)
                restored += 1

    return RestoreResult(restored_count=restored, skipped_count=skipped, error_count=errors)


def list_archives() -> list[Path]:
    """`data/archives/` 配下のアーカイブファイル一覧を新しい順で返す。

    Returns:
        アーカイブ CSV ファイルパスのリスト（更新時刻降順）。
    """
    archive_dir = config.get_archive_dir()
    if not archive_dir.exists():
        return []
    return sorted(
        archive_dir.glob("*.csv"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )


def get_current_record_count() -> int:
    """現在の SQLite 履歴レコード件数を返す。

    Returns:
        履歴テーブルのレコード総数。
    """
    with _connect() as conn:
        (count,) = conn.execute("SELECT COUNT(*) FROM check_history").fetchone()
    return int(count)


def get_last_archive_info() -> tuple[str | None, int | None]:
    """最後にアーカイブを実行したファイル名と件数を返す。

    件数は最新アーカイブ CSV の行数（ヘッダー除く）から算出する。
    アーカイブ未実施の場合は `(None, None)` を返す。

    Returns:
        (ファイル名, 件数) のタプル。未実施時は `(None, None)`。
    """
    archives = list_archives()
    if not archives:
        return (None, None)
    latest = archives[0]
    with latest.open("r", encoding="utf-8-sig", newline="") as f:
        row_count = sum(1 for _ in csv.reader(f))
    # 先頭行はヘッダーなので 1 減算（空ファイル保護）
    count = max(row_count - 1, 0)
    return (latest.name, count)
