"""components 層の純 Python ヘルパー（`_view_helpers`）の単体テスト。

Streamlit に依存しないため通常の pytest で検証できる。日付範囲検証・DataFrame 変換・
免責行付与・行背景色マッピングの振る舞いを固定する。
"""

from __future__ import annotations

from datetime import date, datetime

import pandas as pd
import pytest

from src.components import _view_helpers
from src.models import CheckResult, HistoryRecord
from src.utils.constants import DISCLAIMER_CSV_LABEL, DISCLAIMER_TEXT

_TODAY = date(2026, 5, 30)


def _make_result(**overrides) -> CheckResult:  # type: ignore[no-untyped-def]
    base = {
        "t_number": "T1234567890123",
        "is_valid": True,
        "company_name": "株式会社サンプル",
        "registration_date": date(2023, 10, 1),
        "disposal_date": None,
        "expire_date": None,
        "error_message": None,
        "checked_at": datetime(2026, 5, 30, 12, 0, 0),
        "reference_date": None,
    }
    base.update(overrides)
    return CheckResult(**base)


def test_validate_date_range_requires_start() -> None:
    ok, msg = _view_helpers.validate_date_range(None, None, today=_TODAY)
    assert ok is False
    assert msg != ""


def test_validate_date_range_rejects_future_start() -> None:
    ok, _ = _view_helpers.validate_date_range(date(2026, 6, 1), None, today=_TODAY)
    assert ok is False


def test_validate_date_range_rejects_end_before_start() -> None:
    ok, _ = _view_helpers.validate_date_range(date(2026, 5, 20), date(2026, 5, 10), today=_TODAY)
    assert ok is False


def test_validate_date_range_rejects_over_50_days() -> None:
    ok, _ = _view_helpers.validate_date_range(date(2026, 3, 1), date(2026, 5, 30), today=_TODAY)
    assert ok is False


def test_validate_date_range_rejects_future_end_date() -> None:
    # 開始日は本日以前だが終了日が未来日 → _view_helpers.py 行 45（date_to > today）の分岐。
    ok, msg = _view_helpers.validate_date_range(date(2026, 5, 1), date(2026, 6, 1), today=_TODAY)
    assert ok is False
    assert msg != ""


def test_validate_date_range_accepts_valid_single_day() -> None:
    ok, msg = _view_helpers.validate_date_range(date(2026, 5, 20), None, today=_TODAY)
    assert ok is True
    assert msg == ""


def test_validate_date_range_accepts_within_50_days() -> None:
    ok, _ = _view_helpers.validate_date_range(date(2026, 5, 1), date(2026, 5, 30), today=_TODAY)
    assert ok is True


def test_build_date_range_single_day_when_no_end() -> None:
    assert _view_helpers.build_date_range(date(2026, 5, 20), None) == [date(2026, 5, 20)]


def test_build_date_range_expands_inclusive() -> None:
    result = _view_helpers.build_date_range(date(2026, 5, 1), date(2026, 5, 3))
    assert result == [date(2026, 5, 1), date(2026, 5, 2), date(2026, 5, 3)]


def test_results_to_dataframe_columns_and_labels() -> None:
    df = _view_helpers.results_to_dataframe(
        [_make_result(is_valid=True), _make_result(is_valid=False)]
    )
    assert list(df.columns) == ["T番号", "判定", "事業者名", "登録日", "照合基準日", "エラー内容"]
    assert df.iloc[0]["判定"] == "有効"
    assert df.iloc[1]["判定"] == "無効"
    # reference_date が None のときは「当日」表記
    assert df.iloc[0]["照合基準日"] == "当日"


def test_results_to_dataframe_reference_date_rendered() -> None:
    df = _view_helpers.results_to_dataframe([_make_result(reference_date=date(2026, 5, 1))])
    assert df.iloc[0]["照合基準日"] == "2026-05-01"


def test_history_to_dataframe_columns() -> None:
    record = HistoryRecord(
        id=1,
        checked_at=datetime(2026, 5, 30, 9, 0, 0),
        t_number="T1234567890123",
        is_valid=False,
        company_name=None,
        error_message="タイムアウト",
        source_filename="data.csv",
    )
    df = _view_helpers.history_to_dataframe([record])
    assert list(df.columns) == [
        "確認日時",
        "T番号",
        "判定",
        "事業者名",
        "照合基準日",
        "エラー内容",
        "元ファイル",
    ]
    assert df.iloc[0]["判定"] == "無効"
    assert df.iloc[0]["エラー内容"] == "タイムアウト"


def test_history_to_dataframe_reference_date_none_shows_today_label() -> None:
    """reference_date が None のとき「当日」と表示される（MINOR-N2 対応）。"""
    record = HistoryRecord(
        id=2,
        checked_at=datetime(2026, 5, 30, 10, 0, 0),
        t_number="T9234567890123",
        is_valid=True,
        company_name="テスト社",
        error_message=None,
        source_filename=None,
        reference_date=None,
    )
    df = _view_helpers.history_to_dataframe([record])
    assert df.iloc[0]["照合基準日"] == "当日"


def test_history_to_dataframe_reference_date_rendered() -> None:
    """reference_date に日付が入っている場合 ISO 形式（YYYY-MM-DD）で表示される。"""
    record = HistoryRecord(
        id=3,
        checked_at=datetime(2026, 5, 30, 11, 0, 0),
        t_number="T9234567890123",
        is_valid=True,
        company_name="テスト社",
        error_message=None,
        source_filename=None,
        reference_date=date(2026, 5, 1),
    )
    df = _view_helpers.history_to_dataframe([record])
    assert df.iloc[0]["照合基準日"] == "2026-05-01"


@pytest.mark.parametrize(
    ("row_data", "expected_color"),
    [
        ({"判定": "有効", "エラー内容": ""}, "#C8E6C9"),
        ({"判定": "無効", "エラー内容": ""}, "#FFCDD2"),
        ({"判定": "無効", "エラー内容": "通信エラー"}, "#FFF9C4"),
    ],
)
def test_row_background_color(row_data: dict, expected_color: str) -> None:
    styles = _view_helpers.row_background(pd.Series(row_data))
    assert all(expected_color in s for s in styles)
    assert len(styles) == len(row_data)


def test_append_disclaimer_to_csv_adds_disclaimer_line() -> None:
    csv_bytes = "T番号,判定\nT1234567890123,有効\n".encode("utf-8-sig")
    result = _view_helpers.append_disclaimer_to_csv(csv_bytes)
    text = result.decode("utf-8-sig")
    assert DISCLAIMER_TEXT in text
    # 免責行は【免責事項】ラベル付きで付与され、法的文言はそのまま含まれる。
    assert text.rstrip().endswith(f'"{DISCLAIMER_CSV_LABEL}{DISCLAIMER_TEXT}"')


def test_append_disclaimer_adds_newline_when_missing() -> None:
    # 末尾に改行のない CSV → _view_helpers.py 行 123（not text.endswith("\n")）の分岐。
    csv_bytes = "T番号,判定\nT1234567890123,有効".encode("utf-8-sig")  # 末尾 \n なし
    result = _view_helpers.append_disclaimer_to_csv(csv_bytes)
    text = result.decode("utf-8-sig")
    assert DISCLAIMER_TEXT in text
    # 改行が補われ、データ行と免責行が分離されていること
    assert "有効\n" in text
    assert text.rstrip().endswith(f'"{DISCLAIMER_CSV_LABEL}{DISCLAIMER_TEXT}"')


def test_append_disclaimer_preserves_bom() -> None:
    csv_bytes = "a,b\n1,2\n".encode("utf-8-sig")
    result = _view_helpers.append_disclaimer_to_csv(csv_bytes)
    assert result.startswith(b"\xef\xbb\xbf")
