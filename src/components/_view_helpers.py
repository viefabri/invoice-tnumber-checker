"""components 層から切り出した純 Python ヘルパー。

Streamlit に依存しない（`import streamlit` を持ち込まない）ことでロジック単体を
pytest で検証できるようにする。日付範囲の妥当性検証・CheckResult / HistoryRecord の
表示用 DataFrame 変換・免責行付与など、UI 描画から分離できる純粋関数を集約する。
"""

from __future__ import annotations

from datetime import date, timedelta

import pandas as pd

from src.models import CheckResult, HistoryRecord
from src.utils.constants import (
    DISCLAIMER_CSV_LABEL,
    DISCLAIMER_TEXT,
    REFERENCE_DATE_MAX_RANGE_DAYS,
)

# 表示用ラベル
_VALID_LABEL = "有効"
_INVALID_LABEL = "無効"


def validate_date_range(
    date_from: date | None,
    date_to: date | None,
    today: date | None = None,
) -> tuple[bool, str]:
    """照合基準日（開始日・終了日）の妥当性を検証する（API_specification.md §1.4）。

    Args:
        date_from: 開始日。必須（`None` はエラー）。
        date_to: 終了日。省略可（`None` は開始日のみの単日指定）。
        today: 当日。テスト容易性のため注入可（既定は `date.today()`）。

    Returns:
        (True, "")   : 妥当
        (False, msg) : 不正（ユーザー向けメッセージ）
    """
    today = today or date.today()
    if date_from is None:
        return (False, "照合する開始日を選んでください。")
    if date_from > today:
        return (False, "未来の日付は指定できません。本日以前の日付を選んでください。")
    if date_to is not None:
        if date_to > today:
            return (False, "未来の日付は指定できません。本日以前の日付を選んでください。")
        if date_to < date_from:
            return (False, "終了日は開始日より後の日付を選んでください。")
        if (date_to - date_from).days > REFERENCE_DATE_MAX_RANGE_DAYS:
            return (
                False,
                f"期間は{REFERENCE_DATE_MAX_RANGE_DAYS}日以内にしてください。",
            )
    return (True, "")


def build_date_range(date_from: date, date_to: date | None) -> list[date]:
    """開始日〜終了日を 1 日刻みの日付リストに展開する（終了日省略時は単日）。"""
    if date_to is None or date_to == date_from:
        return [date_from]
    days = (date_to - date_from).days
    return [date_from + timedelta(days=i) for i in range(days + 1)]


def _judgement_label(result: CheckResult) -> str:
    """CheckResult を表示用判定ラベル（有効/無効）へ変換する。"""
    return _VALID_LABEL if result.is_valid else _INVALID_LABEL


def results_to_dataframe(results: list[CheckResult]) -> pd.DataFrame:
    """CheckResult リストを表示用 DataFrame に変換する。"""
    return pd.DataFrame(
        [
            {
                "T番号": r.t_number,
                "判定": _judgement_label(r),
                "事業者名": r.company_name or "",
                "登録日": r.registration_date.isoformat() if r.registration_date else "",
                "照合基準日": r.reference_date.isoformat() if r.reference_date else "当日",
                "エラー内容": r.error_message or "",
            }
            for r in results
        ],
        columns=["T番号", "判定", "事業者名", "登録日", "照合基準日", "エラー内容"],
    )


def history_to_dataframe(records: list[HistoryRecord]) -> pd.DataFrame:
    """HistoryRecord リストを表示用 DataFrame に変換する。

    照合基準日（reference_date）列を含む。`None` は「当日」と表示する。
    実 API は referenceDate パラメータを無視するため、この列はユーザーが
    指定・記録した基準日であり、実際の照合日と異なる場合があることに注意。
    """
    return pd.DataFrame(
        [
            {
                "確認日時": r.checked_at.isoformat(sep=" ", timespec="seconds"),
                "T番号": r.t_number,
                "判定": _VALID_LABEL if r.is_valid else _INVALID_LABEL,
                "事業者名": r.company_name or "",
                "照合基準日": r.reference_date.isoformat() if r.reference_date else "当日",
                "エラー内容": r.error_message or "",
                "元ファイル": r.source_filename or "",
            }
            for r in records
        ],
        columns=["確認日時", "T番号", "判定", "事業者名", "照合基準日", "エラー内容", "元ファイル"],
    )


def row_background(row: pd.Series) -> list[str]:
    """結果 DataFrame の 1 行を判定に応じた背景色 CSS にマップする（画面フロー図 §6）。

    エラー=黄 / 有効=緑 / 無効=赤。
    """
    if row.get("エラー内容"):
        color = "background-color: #FFF9C4"  # 黄
    elif row.get("判定") == _VALID_LABEL:
        color = "background-color: #C8E6C9"  # 緑
    else:
        color = "background-color: #FFCDD2"  # 赤
    return [color] * len(row)


def append_disclaimer_to_csv(csv_bytes: bytes) -> bytes:
    """エクスポート CSV の末尾に免責事項行を追加する（API_specification.md §3.2）。

    免責文の先頭に `【免責事項】` ラベルを付け、データ行やエラー内容と
    見分けやすくする（法的文言 `DISCLAIMER_TEXT` 自体は変更しない）。
    """
    text = csv_bytes.decode("utf-8-sig")
    if not text.endswith("\n"):
        text += "\n"
    text += f'"{DISCLAIMER_CSV_LABEL}{DISCLAIMER_TEXT}"\n'
    return text.encode("utf-8-sig")
