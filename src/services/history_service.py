"""SQLite ベースのチェック履歴サービス。

詳細設計書 §2.5 / DB_schema.md に従う。標準ライブラリ `sqlite3` のみを使用し、
WHERE 句は必ずパラメタライズドクエリで構築する（SQL インジェクション対策）。
"""

from __future__ import annotations

import sqlite3
from datetime import date, datetime
from io import BytesIO

import pandas as pd

from src.models import CheckResult, HistoryRecord
from src.utils import config

_INIT_DDL = """
CREATE TABLE IF NOT EXISTS check_history (
    id              INTEGER  PRIMARY KEY AUTOINCREMENT,
    checked_at      TEXT     NOT NULL,
    t_number        TEXT     NOT NULL,
    reference_date  TEXT,
    is_valid        INTEGER  NOT NULL,
    company_name    TEXT,
    error_message   TEXT,
    source_filename TEXT
);
CREATE INDEX IF NOT EXISTS idx_check_history_checked_at
    ON check_history (checked_at);
CREATE INDEX IF NOT EXISTS idx_check_history_t_number
    ON check_history (t_number);
"""

# CSV エクスポートのカラム順（DB_schema.md §6.2 準拠）
_CSV_COLUMNS = [
    "id",
    "checked_at",
    "t_number",
    "reference_date",
    "is_valid",
    "company_name",
    "error_message",
    "source_filename",
]


def _connect() -> sqlite3.Connection:
    """DB に接続し、テーブル未作成なら初期化する（冪等）。"""
    db_path = config.get_db_path()
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.executescript(_INIT_DDL)
    return conn


def record(result: CheckResult, source_filename: str | None = None) -> None:
    """チェック結果を SQLite に 1 件保存する。

    Args:
        result: 保存対象の `CheckResult`。
        source_filename: 一括処理時の元ファイル名（任意）。
    """
    checked_at = result.checked_at.isoformat(sep=" ", timespec="seconds")
    reference_date = (
        result.reference_date.isoformat() if result.reference_date is not None else None
    )
    with _connect() as conn:
        conn.execute(
            """
            INSERT INTO check_history
                (checked_at, t_number, reference_date, is_valid,
                 company_name, error_message, source_filename)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                checked_at,
                result.t_number,
                reference_date,
                1 if result.is_valid else 0,
                result.company_name,
                result.error_message,
                source_filename,
            ),
        )


def get_records(
    start_date: date | None = None,
    end_date: date | None = None,
    t_number: str | None = None,
) -> list[HistoryRecord]:
    """条件で絞り込んだ履歴を日時降順で返す。

    Args:
        start_date: 開始日（含む）。`None` の場合は下限なし。
        end_date: 終了日（含む。当日の終端まで含める）。`None` の場合は上限なし。
        t_number: T 番号の部分一致検索文字列。`None`/空文字は無視。

    Returns:
        条件に一致する履歴レコードのリスト（日時降順）。
    """
    clauses: list[str] = []
    params: list[str] = []

    if start_date is not None:
        clauses.append("checked_at >= ?")
        params.append(start_date.isoformat())
    if end_date is not None:
        # 終了日の終端（翌日 00:00 未満）まで含めるため辞書順上限を付与
        clauses.append("checked_at <= ?")
        params.append(f"{end_date.isoformat()} 23:59:59")
    if t_number:
        # LIKE のメタ文字（% _ \）をエスケープし、ユーザー入力を部分一致のリテラルとして扱う。
        # 未エスケープだと "%" 入力で全件、"_" 入力で任意1文字マッチが発生する。
        clauses.append(r"t_number LIKE ? ESCAPE '\'")
        params.append(f"%{_escape_like(t_number)}%")

    sql = "SELECT * FROM check_history"
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    sql += " ORDER BY checked_at DESC"

    with _connect() as conn:
        rows = conn.execute(sql, params).fetchall()

    return [_row_to_record(row) for row in rows]


def _escape_like(value: str) -> str:
    r"""LIKE パターン中のメタ文字（`\` `%` `_`）を `\` でエスケープする。

    エスケープ文字 `\` 自身を最初に処理すること（後続置換の二重エスケープ防止）。
    """
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _row_to_record(row: sqlite3.Row) -> HistoryRecord:
    """`sqlite3.Row` を `HistoryRecord` に変換する。"""
    ref_str = row["reference_date"]
    reference_date = date.fromisoformat(ref_str) if ref_str else None
    return HistoryRecord(
        id=row["id"],
        checked_at=datetime.fromisoformat(row["checked_at"]),
        t_number=row["t_number"],
        reference_date=reference_date,
        is_valid=bool(row["is_valid"]),
        company_name=row["company_name"],
        error_message=row["error_message"],
        source_filename=row["source_filename"],
    )


def export_csv(records: list[HistoryRecord]) -> bytes:
    """履歴レコードリストを UTF-8 BOM 付き CSV バイト列に変換する。

    BOM 付き（`utf-8-sig`）にすることで Excel で開いた際の文字化けを防ぐ。

    Args:
        records: エクスポート対象の履歴レコードリスト。

    Returns:
        CSV 形式のバイト列。
    """
    df = pd.DataFrame(
        [
            {
                "id": r.id,
                "checked_at": r.checked_at.isoformat(sep=" ", timespec="seconds"),
                "t_number": r.t_number,
                "reference_date": (r.reference_date.isoformat() if r.reference_date else ""),
                "is_valid": 1 if r.is_valid else 0,
                "company_name": r.company_name,
                "error_message": r.error_message,
                "source_filename": r.source_filename,
            }
            for r in records
        ],
        columns=_CSV_COLUMNS,
    )
    buffer = BytesIO()
    df.to_csv(buffer, index=False, encoding="utf-8-sig")
    return buffer.getvalue()
