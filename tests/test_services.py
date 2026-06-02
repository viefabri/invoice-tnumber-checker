"""services 層の単体テスト。

- 国税庁 API モック（responses）: JSON 成功 / CSV エラー / 429 / 401 / timeout
- keyring モック（pytest-mock）
- SQLite は tmp_path のテンポラリ DB（config をモンキーパッチ）
"""

from __future__ import annotations

import sqlite3
from datetime import date, datetime
from io import BytesIO
from pathlib import Path

import keyring
import pandas as pd
import pytest
import requests
import responses

from src.models import CheckResult, HistoryRecord
from src.services import (
    archive_service,
    credential_service,
    file_processor,
    history_service,
    t_number_validator,
)
from src.utils import config
from src.utils.constants import (
    NTA_API_BASE_URL,
    NTA_API_NUM_PATH,
)
from src.utils.exceptions import (
    ApiError,
    FileProcessError,
    InvalidApiKeyError,
    MaintenanceError,
    RateLimitError,
    TooManyItemsError,
)

# モジュラス9チェックデジット正常な番号（国税庁公式仕様: 奇数位×1/偶数位×2）
VALID_T = "T9234567890123"  # cd=9 正常（接続テスト・モック入力に使用）
VALID_T2 = "T8234567890124"  # cd=8 正常（バッチ2件目用）
SKYMARK_T = "T7010801019529"  # 実在登録番号（スカイマーク）・cd=7 正常
INVALID_CD_T = "T1234567890123"  # 形式は正しいがチェックデジット不正（cd 期待=9, 実=1）
UNREGISTERED_T = "T9999999999999"  # cd=9 正常だが未登録想定（announcement に現れない）

# check_batch の分割テスト用: 形式 OK（チェックデジット正常）な番号 21 件
# calc: cd = 9 - ((odd_sum + even_sum*2) % 9) で算出済み（0 → 9）
_BATCH_VALID_NUMBERS: list[str] = [
    "T8000000000001",
    "T7000000000002",
    "T6000000000003",
    "T5000000000004",
    "T4000000000005",
    "T3000000000006",
    "T2000000000007",
    "T1000000000008",
    "T9000000000009",
    "T7000000000010",
    "T6000000000011",
    "T5000000000012",
    "T4000000000013",
    "T3000000000014",
    "T2000000000015",
    "T1000000000016",
    "T9000000000017",
    "T8000000000018",
    "T7000000000019",
    "T5000000000020",
    "T4000000000021",
]

# 国税庁 Web-API 番号照会エンドポイント（/1/num 方式）
NUM_URL = f"{NTA_API_BASE_URL}{NTA_API_NUM_PATH}"


# --------------------------------------------------------------------------- #
# config をテンポラリ DB に向ける fixture
# --------------------------------------------------------------------------- #
@pytest.fixture(autouse=True)
def _temp_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db_path = tmp_path / "history.db"
    archive_dir = tmp_path / "archives"
    monkeypatch.setattr("src.utils.config.get_db_path", lambda: db_path)
    monkeypatch.setattr("src.utils.config.get_archive_dir", lambda: archive_dir)


# --------------------------------------------------------------------------- #
# t_number_validator: 形式 / チェックデジット
# --------------------------------------------------------------------------- #
def test_validate_format_accepts_valid_checkdigit() -> None:
    ok, msg = t_number_validator.validate_format(VALID_T)
    assert ok is True
    assert msg == ""


def test_validate_format_rejects_bad_checkdigit() -> None:
    ok, msg = t_number_validator.validate_format(INVALID_CD_T)
    assert ok is False
    assert msg != ""


def test_validate_checkdigit_internal() -> None:
    assert t_number_validator._validate_checkdigit(VALID_T) is True
    assert t_number_validator._validate_checkdigit(INVALID_CD_T) is False


def test_validate_checkdigit_skymark_real_number() -> None:
    """実在登録番号スカイマーク（T7010801019529・検査用数字7）が valid。

    国税庁公式の重み（奇数位×1・偶数位×2）で expected=7 となり実コードで合格する。
    重みが逆だと expected=2 となり実在番号を弾いてしまう（v2.0 のバグ）。
    """
    assert t_number_validator._validate_checkdigit(SKYMARK_T) is True
    # 末尾1桁を変えると不正になる（チェックデジットが効いている確認）
    assert t_number_validator._validate_checkdigit("T7010801019528") is False


# --------------------------------------------------------------------------- #
# t_number_validator: check_single（API モック）
# --------------------------------------------------------------------------- #
@responses.activate
def test_check_single_valid_json() -> None:
    """type=21 JSON 成功・announcement[] 1 件・disposalDate/expireDate は空文字。"""
    responses.add(
        responses.GET,
        NUM_URL,
        json={
            "lastUpdateDate": "2026-05-28",
            "count": "1",
            "announcement": [
                {
                    "registratedNumber": VALID_T,
                    "name": "株式会社サンプル",
                    "registrationDate": "2023-10-01",
                    "disposalDate": "",
                    "expireDate": "",
                }
            ],
        },
        status=200,
    )
    result = t_number_validator.check_single(VALID_T, "API_ID")
    assert result.is_valid is True
    assert result.company_name == "株式会社サンプル"
    assert result.registration_date == date(2023, 10, 1)


@responses.activate
def test_check_single_unregistered_empty_announcement() -> None:
    """announcement が空配列（count="0"）= 未登録。"""
    responses.add(
        responses.GET,
        NUM_URL,
        json={"lastUpdateDate": "2026-05-28", "count": "0", "announcement": []},
        status=200,
    )
    result = t_number_validator.check_single(VALID_T, "API_ID")
    assert result.is_valid is False
    assert result.company_name is None


@responses.activate
def test_check_single_unmatched_number_is_unregistered() -> None:
    """announcement に入力番号が無い（別番号のみ）→ 突合失敗で未登録扱い。"""
    responses.add(
        responses.GET,
        NUM_URL,
        json={
            "count": "1",
            "announcement": [{"registratedNumber": VALID_T2, "name": "別会社"}],
        },
        status=200,
    )
    result = t_number_validator.check_single(VALID_T, "API_ID")
    assert result.is_valid is False
    assert result.company_name is None


@responses.activate
def test_check_single_disposed_is_invalid() -> None:
    """disposalDate に日付が入る = 取消済み → is_valid False。"""
    responses.add(
        responses.GET,
        NUM_URL,
        json={
            "count": "1",
            "announcement": [
                {
                    "registratedNumber": VALID_T,
                    "name": "取消済み商事",
                    "disposalDate": "2025-01-01",
                    "expireDate": "",
                }
            ],
        },
        status=200,
    )
    result = t_number_validator.check_single(VALID_T, "API_ID")
    assert result.is_valid is False
    assert result.disposal_date == date(2025, 1, 1)


@responses.activate
def test_check_single_company_name_falls_back_to_trade_name() -> None:
    """個人事業主で name が空の場合 tradeName を採用（§1.6 優先順位）。"""
    responses.add(
        responses.GET,
        NUM_URL,
        json={
            "count": "1",
            "announcement": [
                {
                    "registratedNumber": VALID_T,
                    "name": "",
                    "tradeName": "やまだ商店",
                    "disposalDate": "",
                    "expireDate": "",
                }
            ],
        },
        status=200,
    )
    result = t_number_validator.check_single(VALID_T, "API_ID")
    assert result.is_valid is True
    assert result.company_name == "やまだ商店"


@responses.activate
def test_check_single_csv_error_response_carries_code() -> None:
    """エラー時は CSV（type=21 でも 4xx は CSV）→ ApiError（api_code 保持）が伝播。

    check_single は ApiError を捕捉しないため呼び出し側へ伝播する。
    """
    responses.add(
        responses.GET,
        NUM_URL,
        body="0004,登録番号1は14桁で指定してください。",
        status=400,
        content_type="text/csv; charset=UTF-8",
    )
    with pytest.raises(ApiError) as exc_info:
        t_number_validator.check_single(VALID_T, "API_ID")
    assert exc_info.value.api_code == "0004"


@responses.activate
def test_check_single_401_raises_invalid_key() -> None:
    responses.add(
        responses.GET,
        NUM_URL,
        body="",
        status=401,
    )
    with pytest.raises(InvalidApiKeyError):
        t_number_validator.check_single(VALID_T, "BAD_ID")


@responses.activate
def test_check_single_429_raises_rate_limit() -> None:
    responses.add(
        responses.GET,
        NUM_URL,
        body="",
        status=429,
    )
    with pytest.raises(RateLimitError):
        t_number_validator.check_single(VALID_T, "API_ID")


@responses.activate
def test_check_single_timeout_returns_error_result() -> None:
    responses.add(
        responses.GET,
        NUM_URL,
        body=requests.Timeout("timed out"),
    )
    result = t_number_validator.check_single(VALID_T, "API_ID")
    assert result.is_valid is False
    assert result.error_message is not None


# --------------------------------------------------------------------------- #
# t_number_validator: check_batch
# --------------------------------------------------------------------------- #
@responses.activate
def test_check_batch_progress_and_results(mocker) -> None:  # type: ignore[no-untyped-def]
    mocker.patch("time.sleep")  # ウェイトをスキップ
    numbers = [VALID_T, VALID_T2]
    # announcement には VALID_T のみ → VALID_T2 は突合失敗（未登録）
    responses.add(
        responses.GET,
        NUM_URL,
        json={
            "count": "1",
            "announcement": [
                {"registratedNumber": VALID_T, "name": "A社", "disposalDate": "", "expireDate": ""}
            ],
        },
        status=200,
    )
    calls: list[tuple[int, int]] = []
    results = t_number_validator.check_batch(
        numbers, "API_ID", progress_callback=lambda c, t: calls.append((c, t))
    )
    assert len(results) == 2
    assert [r.t_number for r in results] == numbers  # 入力順を維持
    assert results[0].is_valid is True
    assert results[1].is_valid is False  # announcement に無い = 未登録
    assert calls == [(1, 1)]


@responses.activate
def test_check_batch_splits_into_chunks_of_ten(mocker) -> None:  # type: ignore[no-untyped-def]
    """11 件 → 10 件 + 1 件の 2 リクエストに分割される。"""
    mocker.patch("time.sleep")
    first = _BATCH_VALID_NUMBERS[:10]  # 形式 OK（チェックデジット正常）な 10 件
    second = [VALID_T]
    all_numbers = first + second
    # 1 バッチ目（10件・全て未登録）
    responses.add(responses.GET, NUM_URL, json={"count": "0", "announcement": []}, status=200)
    # 2 バッチ目（1件・登録済み）
    responses.add(
        responses.GET,
        NUM_URL,
        json={
            "count": "1",
            "announcement": [
                {"registratedNumber": VALID_T, "name": "Z社", "disposalDate": "", "expireDate": ""}
            ],
        },
        status=200,
    )
    calls: list[tuple[int, int]] = []
    results = t_number_validator.check_batch(
        all_numbers, "API_ID", progress_callback=lambda c, t: calls.append((c, t))
    )
    assert len(results) == 11
    assert [r.t_number for r in results] == all_numbers
    assert results[10].is_valid is True
    assert calls == [(1, 2), (2, 2)]  # 全 2 バッチ
    assert len(responses.calls) == 2  # 2 リクエストのみ


@responses.activate
def test_check_batch_rate_limit_keeps_processed(mocker) -> None:  # type: ignore[no-untyped-def]
    mocker.patch("time.sleep")
    first = _BATCH_VALID_NUMBERS[:10]  # 形式 OK（チェックデジット正常）な 10 件
    second = [VALID_T]
    all_numbers = first + second
    responses.add(responses.GET, NUM_URL, json={"count": "0", "announcement": []}, status=200)
    responses.add(
        responses.GET,
        NUM_URL,
        body="",
        status=429,
    )
    with pytest.raises(RateLimitError) as exc_info:
        t_number_validator.check_batch(all_numbers, "API_ID")
    assert len(exc_info.value.processed_results) == 10


def test_check_batch_empty_returns_empty() -> None:
    assert t_number_validator.check_batch([], "API_ID") == []


# --------------------------------------------------------------------------- #
# credential_service.validate_api_id（API モック）
# --------------------------------------------------------------------------- #
@responses.activate
def test_validate_api_id_success() -> None:
    """接続テスト番号で HTTP 200（count="0"）→ 認証成立。"""
    responses.add(
        responses.GET,
        NUM_URL,
        json={"count": "0", "announcement": []},
        status=200,
    )
    ok, msg = credential_service.validate_api_id("GOOD_ID")
    assert ok is True
    assert msg == ""


@responses.activate
def test_validate_api_id_invalid_key() -> None:
    responses.add(
        responses.GET,
        NUM_URL,
        body="",
        status=403,
    )
    ok, msg = credential_service.validate_api_id("BAD_ID")
    assert ok is False
    assert msg != ""


@responses.activate
def test_validate_api_id_timeout() -> None:
    responses.add(
        responses.GET,
        NUM_URL,
        body=requests.Timeout("timed out"),
    )
    ok, msg = credential_service.validate_api_id("ID")
    assert ok is False
    assert msg != ""


# --------------------------------------------------------------------------- #
# history_service
# --------------------------------------------------------------------------- #
def _sample_result(t: str = VALID_T, valid: bool = True) -> CheckResult:
    return CheckResult(
        t_number=t,
        is_valid=valid,
        company_name="テスト社" if valid else None,
        registration_date=None,
        disposal_date=None,
        expire_date=None,
        error_message=None,
        checked_at=datetime(2026, 5, 30, 10, 0, 0),
    )


def test_history_record_and_get() -> None:
    history_service.record(_sample_result(), source_filename="in.xlsx")
    records = history_service.get_records()
    assert len(records) == 1
    assert records[0].t_number == VALID_T
    assert records[0].source_filename == "in.xlsx"
    assert records[0].is_valid is True


def test_history_get_filter_by_t_number() -> None:
    history_service.record(_sample_result(t=VALID_T))
    history_service.record(_sample_result(t="T9999999999999"))
    records = history_service.get_records(t_number="9234567890123")
    assert len(records) == 1
    assert records[0].t_number == VALID_T


def test_history_get_filter_by_date() -> None:
    history_service.record(_sample_result())
    in_range = history_service.get_records(start_date=date(2026, 5, 30), end_date=date(2026, 5, 30))
    out_range = history_service.get_records(start_date=date(2026, 6, 1), end_date=date(2026, 6, 2))
    assert len(in_range) == 1
    assert len(out_range) == 0


def test_export_csv_has_bom() -> None:
    record = HistoryRecord(
        id=1,
        checked_at=datetime(2026, 5, 30, 10, 0, 0),
        t_number=VALID_T,
        is_valid=True,
        company_name="テスト社",
        error_message=None,
        source_filename=None,
    )
    data = history_service.export_csv([record])
    assert data.startswith(b"\xef\xbb\xbf")  # UTF-8 BOM
    assert "テスト社".encode() in data


def test_get_records_returns_reference_date() -> None:
    """BUG-A 回帰: _row_to_record 経由で reference_date が読み返される。"""
    result = _sample_result()
    result.reference_date = date(2026, 1, 15)
    history_service.record(result)
    records = history_service.get_records()  # _row_to_record() を通すこと
    assert records[0].reference_date == date(2026, 1, 15)


def test_get_records_reference_date_none_when_not_set() -> None:
    """BUG-A 回帰: reference_date 未指定（当日照合）は None として読み返される。"""
    result = _sample_result()
    assert result.reference_date is None
    history_service.record(result)
    records = history_service.get_records()
    assert records[0].reference_date is None


def test_export_csv_includes_reference_date_column() -> None:
    """BUG-B 回帰: export_csv 出力に reference_date 列と値が含まれる。"""
    record = HistoryRecord(
        id=1,
        checked_at=datetime(2026, 5, 30, 10, 0, 0),
        t_number=VALID_T,
        reference_date=date(2026, 1, 15),
        is_valid=True,
        company_name="テスト社",
        error_message=None,
        source_filename=None,
    )
    data = history_service.export_csv([record])
    df = pd.read_csv(BytesIO(data), encoding="utf-8-sig", dtype=str)
    assert "reference_date" in df.columns
    assert df.iloc[0]["reference_date"] == "2026-01-15"
    # DB_schema.md §6.2 のカラム順（t_number と is_valid の間）に一致すること
    cols = list(df.columns)
    assert cols.index("reference_date") == cols.index("t_number") + 1
    assert cols.index("reference_date") == cols.index("is_valid") - 1


def test_export_csv_reference_date_none_outputs_empty_field() -> None:
    """MINOR-N1 回帰: reference_date=None の場合 raw CSV に空フィールドが出力される。

    pandas DataFrame の None → 空文字変換は df.to_csv() レベルでは空フィールド（`,,`）
    として正しく出力される。pd.read_csv(dtype=str) で読み直すと NaN になるが、
    raw CSV テキスト自体は空フィールドが正しく記録されている（Excel = 空セル表示）。
    archive_service.restore_from_csv() は csv.DictReader 経由なため影響を受けない。
    """
    record_none = HistoryRecord(
        id=1,
        checked_at=datetime(2026, 5, 30, 10, 0, 0),
        t_number=VALID_T,
        reference_date=None,  # None ケース
        is_valid=True,
        company_name="テスト社",
        error_message=None,
        source_filename=None,
    )
    data = history_service.export_csv([record_none])

    # raw CSV テキストレベルで reference_date フィールドが空であることを確認
    # "t_number,reference_date,is_valid" 列で reference_date が空（`,,` の形）
    csv_text = data.decode("utf-8-sig")
    lines = csv_text.strip().splitlines()
    assert len(lines) == 2  # ヘッダー + 1 データ行
    header_cols = lines[0].split(",")
    ref_idx = header_cols.index("reference_date")
    data_cols = lines[1].split(",")
    # reference_date フィールドは空文字列
    assert data_cols[ref_idx] == "", (
        f"reference_date=None のとき raw CSV のフィールドが空であるはず: {data_cols[ref_idx]!r}"
    )


# --------------------------------------------------------------------------- #
# file_processor
# --------------------------------------------------------------------------- #
class _FakeUpload:
    """`st.file_uploader` 由来オブジェクトの最小再現（`.name` + seekable stream）。

    read/seek/tell 等のストリーム操作は内部 BytesIO に委譲する（openpyxl は
    tell を要求し、CSV フォールバックは seek で先頭に巻き戻す）。
    """

    def __init__(self, name: str, data: bytes) -> None:
        self.name = name
        self._buf = BytesIO(data)

    def __getattr__(self, item: str):  # type: ignore[no-untyped-def]
        # name / _buf 以外（read/seek/tell/readable など）は BytesIO に委譲
        return getattr(self._buf, item)


def test_load_csv_and_extract() -> None:
    csv_bytes = "T番号\nT9234567890123\nT9999999999999\n".encode()
    upload = _FakeUpload("data.csv", csv_bytes)
    df, sheets = file_processor.load_file(upload)
    assert sheets == []
    numbers = file_processor.extract_t_numbers(df, "T番号", has_header=True)
    assert numbers == [VALID_T, "T9999999999999"]


def test_extract_no_header_by_index() -> None:
    df = pd.DataFrame({0: ["T9234567890123", "T9999999999999"]})
    numbers = file_processor.extract_t_numbers(df, "0", has_header=False)
    assert numbers == [VALID_T, "T9999999999999"]


def test_extract_too_many_raises() -> None:
    df = pd.DataFrame({0: [f"T{i:013d}" for i in range(501)]})
    with pytest.raises(TooManyItemsError):
        file_processor.extract_t_numbers(df, "0", has_header=False)


def test_load_unsupported_extension_raises() -> None:
    upload = _FakeUpload("data.txt", b"x")
    with pytest.raises(FileProcessError):
        file_processor.load_file(upload)


def test_extract_missing_column_raises() -> None:
    df = pd.DataFrame({0: ["ヘッダ"], 1: ["値"]})
    with pytest.raises(FileProcessError):
        file_processor.extract_t_numbers(df, "存在しない列", has_header=True)


# --------------------------------------------------------------------------- #
# archive_service
# --------------------------------------------------------------------------- #
def test_archive_and_counts() -> None:
    old = _sample_result(t=VALID_T)
    old.checked_at = datetime(2026, 1, 1, 0, 0, 0)
    new = _sample_result(t="T9999999999999")
    new.checked_at = datetime(2026, 5, 30, 0, 0, 0)
    history_service.record(old)
    history_service.record(new)
    assert archive_service.get_current_record_count() == 2

    res = archive_service.archive(before_date=date(2026, 3, 1))
    assert res.archived_count == 1
    assert res.archive_path.exists()
    assert archive_service.get_current_record_count() == 1

    archives = archive_service.list_archives()
    assert len(archives) == 1
    name, count = archive_service.get_last_archive_info()
    assert name == res.archive_path.name
    assert count == 1


def test_restore_skips_duplicates_and_counts_errors(tmp_path: Path) -> None:
    # 既存に 1 件投入
    existing = _sample_result(t=VALID_T)
    existing.checked_at = datetime(2026, 5, 30, 10, 0, 0)
    history_service.record(existing)

    csv_path = tmp_path / "restore.csv"
    csv_path.write_text(
        "id,checked_at,t_number,is_valid,company_name,error_message,source_filename\n"
        # 重複（同一 checked_at + t_number）→ skip
        "1,2026-05-30 10:00:00,T9234567890123,1,テスト社,,\n"
        # 新規 → restore
        "2,2026-04-01 09:00:00,T9999999999999,0,,未登録,\n"
        # 壊れた行（is_valid 非数値）→ error
        "3,2026-04-02 09:00:00,T8888888888888,xxx,,,\n"
        # checked_at 欠落 → error
        ",,T7777777777777,1,,,\n",
        encoding="utf-8-sig",
    )
    res = archive_service.restore_from_csv(csv_path)
    assert res.restored_count == 1
    assert res.skipped_count == 1
    assert res.error_count == 2
    assert archive_service.get_current_record_count() == 2


def test_archive_restore_roundtrip_preserves_reference_date() -> None:
    """M4: archive → restore のラウンドトリップで reference_date が保持される。"""
    rec = _sample_result(t=VALID_T)
    rec.checked_at = datetime(2026, 1, 1, 0, 0, 0)
    rec.reference_date = date(2025, 12, 20)
    history_service.record(rec, source_filename="src.csv")

    res = archive_service.archive(before_date=date(2026, 3, 1))
    assert res.archived_count == 1
    # アーカイブ CSV に reference_date 列が含まれていること
    with res.archive_path.open("r", encoding="utf-8-sig", newline="") as f:
        header = f.readline().strip().split(",")
    assert "reference_date" in header
    assert archive_service.get_current_record_count() == 0

    restore_res = archive_service.restore_from_csv(res.archive_path)
    assert restore_res.restored_count == 1

    with history_service._connect() as conn:
        (stored,) = conn.execute(
            "SELECT reference_date FROM check_history WHERE t_number = ?", (VALID_T,)
        ).fetchone()
    assert stored == "2025-12-20"


def test_get_last_archive_info_none_when_empty() -> None:
    assert archive_service.get_last_archive_info() == (None, None)
    assert archive_service.list_archives() == []


# --------------------------------------------------------------------------- #
# Cross QC R1 回帰テスト
# --------------------------------------------------------------------------- #
@responses.activate
def test_check_single_invalid_json_raises_api_error() -> None:
    """BUG-1: Content-Type=json だが本文が不正 JSON の場合 ApiError に変換される。

    json.JSONDecodeError（ValueError サブクラス）が check_single の
    requests 例外ハンドラを素通りして伝播しないことを確認する。
    """
    responses.add(
        responses.GET,
        NUM_URL,
        body=b"not valid json at all",
        status=200,
        content_type="application/json",
    )
    with pytest.raises(ApiError):
        t_number_validator.check_single(VALID_T, "API_ID")


@responses.activate
def test_check_batch_api_error_continues_with_error_results(mocker) -> None:  # type: ignore[no-untyped-def]
    """BUG-4: バッチ単体の ApiError（CSV エラー）でも途中結果が失われず入力順を維持。"""
    mocker.patch("time.sleep")
    first = _BATCH_VALID_NUMBERS[:10]  # 形式 OK（チェックデジット正常）な 10 件
    second = [VALID_T]
    all_numbers = first + second
    responses.add(
        responses.GET,
        NUM_URL,
        json={
            "count": "1",
            "announcement": [
                {"registratedNumber": first[0], "name": "A社", "disposalDate": "", "expireDate": ""}
            ],
        },
        status=200,
    )
    # 2 バッチ目は CSV エラー応答（ApiError 相当・致命ではない）
    responses.add(
        responses.GET,
        NUM_URL,
        body="0504,応答形式の項目値が正しくありません。",
        status=400,
        content_type="text/csv; charset=UTF-8",
    )
    results = t_number_validator.check_batch(all_numbers, "API_ID")
    assert len(results) == 11  # 全件分の結果が揃う（入力順維持）
    assert [r.t_number for r in results] == all_numbers
    assert results[0].is_valid is True
    assert results[10].is_valid is False
    assert results[10].error_message is not None


@responses.activate
def test_check_batch_invalid_key_keeps_processed(mocker) -> None:  # type: ignore[no-untyped-def]
    """BUG-4: 致命 InvalidApiKeyError でも中断時点までの結果を保持して送出。"""
    mocker.patch("time.sleep")
    first = _BATCH_VALID_NUMBERS[:10]  # 形式 OK（チェックデジット正常）な 10 件
    second = [VALID_T]
    responses.add(responses.GET, NUM_URL, json={"count": "0", "announcement": []}, status=200)
    responses.add(
        responses.GET,
        NUM_URL,
        body="",
        status=403,
    )
    with pytest.raises(InvalidApiKeyError) as exc_info:
        t_number_validator.check_batch(first + second, "BAD_ID")
    assert len(exc_info.value.processed_results) == 10


@responses.activate
def test_check_single_stores_reference_date() -> None:
    """BUG-3: reference_date が CheckResult に格納される。"""
    ref = date(2026, 1, 15)
    responses.add(
        responses.GET,
        NUM_URL,
        json={
            "count": "1",
            "announcement": [
                {"registratedNumber": VALID_T, "name": "B社", "disposalDate": "", "expireDate": ""}
            ],
        },
        status=200,
    )
    result = t_number_validator.check_single(VALID_T, "API_ID", reference_date=ref)
    assert result.reference_date == ref


def test_history_record_persists_reference_date() -> None:
    """BUG-3: reference_date が DB に保存され、NULL 固定でないことを確認。"""
    result = _sample_result()
    result.reference_date = date(2026, 1, 15)
    history_service.record(result)

    with sqlite3.connect(config.get_db_path()) as conn:
        (stored,) = conn.execute("SELECT reference_date FROM check_history").fetchone()
    assert stored == "2026-01-15"


def test_history_record_reference_date_none() -> None:
    """BUG-3: reference_date 未指定（None=当日）は NULL のまま保存。"""
    history_service.record(_sample_result())

    with sqlite3.connect(config.get_db_path()) as conn:
        (stored,) = conn.execute("SELECT reference_date FROM check_history").fetchone()
    assert stored is None


# --------------------------------------------------------------------------- #
# credential_service.validate_api_id: 429 パス（C3）
# --------------------------------------------------------------------------- #
@responses.activate
def test_validate_api_id_rate_limited() -> None:
    responses.add(
        responses.GET,
        NUM_URL,
        body="",
        status=429,
    )
    ok, msg = credential_service.validate_api_id("ID")
    assert ok is False
    assert "混雑" in msg


# --------------------------------------------------------------------------- #
# file_processor: XLSX 読み込み（C1）/ CP932 CSV（BUG-2）
# --------------------------------------------------------------------------- #
def test_load_xlsx_and_extract() -> None:
    """C1: .xlsx を openpyxl 経由（defusedxml 有効下）で読み、シート名を返す。"""
    df = pd.DataFrame({"A": ["T番号", "T9234567890123", "T9999999999999"]})
    buffer = BytesIO()
    with pd.ExcelWriter(buffer, engine="openpyxl") as writer:
        df.to_excel(writer, index=False, header=False, sheet_name="シート1")
    upload = _FakeUpload("data.xlsx", buffer.getvalue())

    loaded, sheets = file_processor.load_file(upload)
    assert sheets == ["シート1"]
    numbers = file_processor.extract_t_numbers(loaded, "T番号", has_header=True)
    assert numbers == [VALID_T, "T9999999999999"]


def test_load_csv_cp932_encoding() -> None:
    """BUG-2: Excel 由来 CP932（Shift-JIS）CSV が読み込める。"""
    csv_bytes = "会社名,T番号\n株式会社あ,T9234567890123\n".encode("cp932")
    upload = _FakeUpload("data.csv", csv_bytes)
    df, sheets = file_processor.load_file(upload)
    assert sheets == []
    numbers = file_processor.extract_t_numbers(df, "T番号", has_header=True)
    assert numbers == [VALID_T]


def test_load_csv_undecodable_raises() -> None:
    """BUG-2: いずれの文字コードでも読めないバイト列は FileProcessError。"""
    upload = _FakeUpload("data.csv", b"\xff\xfe\x00\x01\x80\x81")
    with pytest.raises(FileProcessError):
        file_processor.load_file(upload)


# --------------------------------------------------------------------------- #
# history_service: LIKE ワイルドカードエスケープ（BUG-5）
# --------------------------------------------------------------------------- #
def test_history_like_wildcard_does_not_match_all() -> None:
    """BUG-5: '%' 入力で全件返らない（リテラルとして扱う）。"""
    history_service.record(_sample_result(t=VALID_T))
    history_service.record(_sample_result(t="T9999999999999"))
    records = history_service.get_records(t_number="%")
    assert records == []


def test_history_like_escapes_underscore() -> None:
    """BUG-5: '_' 入力が任意1文字マッチにならない（リテラル扱い）。"""
    history_service.record(_sample_result(t="TA1234567890"))
    records = history_service.get_records(t_number="T_")
    assert records == []  # "_" を任意1文字として扱えば TA... にマッチしてしまう


def test_history_like_literal_percent_matches() -> None:
    """BUG-5: '%' を含む実データはリテラルとして部分一致する。"""
    history_service.record(_sample_result(t="T50%OFF"))
    records = history_service.get_records(t_number="50%OFF")
    assert len(records) == 1
    assert records[0].t_number == "T50%OFF"


# --------------------------------------------------------------------------- #
# エッジ補強（RW-③ テスト強化）
# --------------------------------------------------------------------------- #
@responses.activate
def test_check_single_503_raises_maintenance_error() -> None:
    """HTTP 503 → MaintenanceError が伝播する（§1.5 ステータス対応表）。"""
    responses.add(
        responses.GET,
        NUM_URL,
        body="",
        status=503,
    )
    with pytest.raises(MaintenanceError):
        t_number_validator.check_single(VALID_T, "API_ID")


@responses.activate
def test_check_single_missing_content_type_treated_as_csv_error() -> None:
    """Content-Type ヘッダー欠落時は CSV エラー扱いになり ApiError を送出する。

    `_parse_response` は Content-Type に "json" を含まない場合 CSV パースを試みるため、
    ヘッダー欠落 = CSV 扱いとなり ApiError（api_code 保持）が伝播する。
    """
    responses.add(
        responses.GET,
        NUM_URL,
        body="0004,登録番号1は14桁で指定してください。",
        status=200,
        content_type="",  # Content-Type を空に（欠落相当）
    )
    with pytest.raises(ApiError):
        t_number_validator.check_single(VALID_T, "API_ID")


@responses.activate
def test_check_batch_20_numbers_splits_into_two_requests(mocker) -> None:  # type: ignore[no-untyped-def]
    """20 件 → 10 件 + 10 件の 2 リクエストに分割される（境界値確認）。"""
    mocker.patch("time.sleep")
    all_numbers = _BATCH_VALID_NUMBERS[:20]  # 形式 OK（チェックデジット正常）な 20 件
    # 1 バッチ目（10件・全て未登録）
    responses.add(responses.GET, NUM_URL, json={"count": "0", "announcement": []}, status=200)
    # 2 バッチ目（10件・全て未登録）
    responses.add(responses.GET, NUM_URL, json={"count": "0", "announcement": []}, status=200)

    calls: list[tuple[int, int]] = []
    results = t_number_validator.check_batch(
        all_numbers, "API_ID", progress_callback=lambda c, t: calls.append((c, t))
    )
    assert len(results) == 20
    assert [r.t_number for r in results] == all_numbers
    assert calls == [(1, 2), (2, 2)]
    assert len(responses.calls) == 2  # 2 リクエスト


@responses.activate
def test_check_batch_21_numbers_splits_into_three_requests(mocker) -> None:  # type: ignore[no-untyped-def]
    """21 件 → 10+10+1 件の 3 リクエストに分割される（境界値確認）。"""
    mocker.patch("time.sleep")
    all_numbers = _BATCH_VALID_NUMBERS[:21]  # 形式 OK（チェックデジット正常）な 21 件
    # 3 バッチ全て未登録
    responses.add(responses.GET, NUM_URL, json={"count": "0", "announcement": []}, status=200)
    responses.add(responses.GET, NUM_URL, json={"count": "0", "announcement": []}, status=200)
    responses.add(responses.GET, NUM_URL, json={"count": "0", "announcement": []}, status=200)

    calls: list[tuple[int, int]] = []
    results = t_number_validator.check_batch(
        all_numbers, "API_ID", progress_callback=lambda c, t: calls.append((c, t))
    )
    assert len(results) == 21
    assert [r.t_number for r in results] == all_numbers
    assert calls == [(1, 3), (2, 3), (3, 3)]
    assert len(responses.calls) == 3  # 3 リクエスト


@responses.activate
def test_check_batch_duplicate_input_preserves_order(mocker) -> None:  # type: ignore[no-untyped-def]
    """バッチに同一番号が重複入力された場合、入力順通り全件分の結果が返る。

    重複入力は valid/invalid どちらも同じ扱い（突合ロジックは登録状態で判断）。
    _index_announcement が重複 announcement エントリを先頭採用するため、両件とも
    正しく突合される（announcement には 1 エントリで十分）。
    """
    mocker.patch("time.sleep")
    # 同一番号 VALID_T を 2 回入力
    numbers = [VALID_T, VALID_T]
    responses.add(
        responses.GET,
        NUM_URL,
        json={
            "count": "1",
            "announcement": [
                {
                    "registratedNumber": VALID_T,
                    "name": "重複テスト社",
                    "disposalDate": "",
                    "expireDate": "",
                }
            ],
        },
        status=200,
    )
    results = t_number_validator.check_batch(numbers, "API_ID")
    assert len(results) == 2
    assert results[0].t_number == VALID_T
    assert results[1].t_number == VALID_T
    # 両件とも announcement に突合されて is_valid=True
    assert results[0].is_valid is True
    assert results[1].is_valid is True


@responses.activate
def test_check_batch_duplicate_unregistered_both_invalid(mocker) -> None:  # type: ignore[no-untyped-def]
    """未登録番号×2件の重複入力で、両件とも is_valid=False・入力順が保持される（M3 対応）。

    is_valid=True 側（登録済み重複）のテストと対称のケース。
    announcement が空配列（count="0"）のとき _build_result(record=None) を通る経路が
    重複入力でも正しく 2 件分の結果を返すことを確認する。
    """
    mocker.patch("time.sleep")
    # 同一の未登録番号 UNREGISTERED_T を 2 回入力
    numbers = [UNREGISTERED_T, UNREGISTERED_T]
    responses.add(
        responses.GET,
        NUM_URL,
        json={"count": "0", "announcement": []},
        status=200,
    )
    results = t_number_validator.check_batch(numbers, "API_ID")

    # 入力と同じ長さの結果が返ること
    assert len(results) == 2, f"結果数が 2 件であるはず: {len(results)}"

    # 入力順が保持されること
    assert results[0].t_number == UNREGISTERED_T
    assert results[1].t_number == UNREGISTERED_T

    # 両件とも未登録（announcement に現れない）= is_valid=False
    assert results[0].is_valid is False, (
        "未登録番号の 1 件目が is_valid=True になりました（announcement 突合ロジックを確認）"
    )
    assert results[1].is_valid is False, (
        "未登録番号の 2 件目が is_valid=True になりました（重複入力の順序保持を確認）"
    )


# --------------------------------------------------------------------------- #
# XQ-001 回帰テスト: 全角数字バイパス防止
# --------------------------------------------------------------------------- #
def test_normalize_full_width_digits_not_prefixed() -> None:
    """XQ-001 回帰: 全角13桁のみの入力に T プレフィックスを補完しない。

    str.isdigit() は全角数字（０-９）でも True を返す旧挙動で T が補完されると
    validate_format の [0-9]{13} パターンを通過しないため API エラーになっていた。
    normalize() が isascii() を加えることで T 補完を行わないことを確認する。
    """
    full_width_13 = "９２３４５６７８９０１２３"  # 全角13桁
    result = t_number_validator.normalize(full_width_13)
    # T は補完されず、そのまま返る
    assert result == full_width_13


def test_validate_format_rejects_full_width_t_number() -> None:
    """XQ-001 回帰: 全角数字を含む T 番号は形式エラーとして弾かれる。

    T＋全角13桁が validate_format を通過して API に送信されないことを保証する。
    """
    full_width_t = "T９234567890123"  # 先頭 T + 全角１文字 + 残り半角
    ok, msg = t_number_validator.validate_format(full_width_t)
    assert ok is False
    assert "半角" in msg or "数字" in msg or "T番号" in msg


def test_normalize_then_validate_full_width_13digits_is_format_error() -> None:
    """XQ-001 回帰: normalize → validate_format パイプで全角13桁が形式エラーになる。

    全角13桁 → normalize → （T 補完なし）→ validate_format で弾かれる経路を確認。
    """
    full_width_13 = "９２３４５６７８９０１２３"
    normalized = t_number_validator.normalize(full_width_13)
    ok, msg = t_number_validator.validate_format(normalized)
    assert ok is False
    assert msg != ""


def test_normalize_ascii_digits_still_prefixed() -> None:
    """XQ-001 修正で半角13桁の T 補完が壊れていないことを確認（回帰防止）。"""
    ascii_13 = "9234567890123"  # 半角13桁
    result = t_number_validator.normalize(ascii_13)
    assert result == "T9234567890123"


# --------------------------------------------------------------------------- #
# UT-017: バッチ全角数字ゲート（R2-001 回帰）
# --------------------------------------------------------------------------- #
@responses.activate
def test_check_batch_full_width_t_number_format_error_not_sent_to_api(  # UT-017
    mocker,  # type: ignore[no-untyped-def]
) -> None:
    """UT-017 R2-001 回帰: 全角 T 番号を含むバッチで形式エラーが API 非到達で返る。

    入力:
      - SKYMARK_T (T7010801019529): 登録済み・形式 OK → API に送る
      - "T９234567890123"（先頭 T + 全角１文字）: 形式 NG → API に送らない

    期待:
      - API リクエスト URL の number パラメータに全角文字が含まれない
      - SKYMARK_T の結果は is_valid=True（スカイマーク登録済み）
      - 全角番号の結果は is_valid=False かつ error_message が形式エラー文言
      - 入力順（SKYMARK_T→全角）が保持される
    """
    mocker.patch("time.sleep")
    full_width_t = "T９234567890123"  # 先頭 T + 全角数字1文字 → validate_format で弾く

    responses.add(
        responses.GET,
        NUM_URL,
        json={
            "lastUpdateDate": "2026-05-30",
            "count": "1",
            "announcement": [
                {
                    "registratedNumber": SKYMARK_T,
                    "name": "スカイマーク株式会社",
                    "registrationDate": "2023-10-01",
                    "disposalDate": "",
                    "expireDate": "",
                }
            ],
        },
        status=200,
    )

    results = t_number_validator.check_batch([SKYMARK_T, full_width_t], "API_ID")

    # 入力順が保持されること
    assert len(results) == 2
    assert results[0].t_number == SKYMARK_T
    assert results[1].t_number == full_width_t

    # SKYMARK_T は登録済み（API から正常応答）
    assert results[0].is_valid is True
    assert results[0].company_name == "スカイマーク株式会社"

    # 全角番号は形式エラー（API に到達しない）
    assert results[1].is_valid is False
    assert results[1].error_message is not None
    assert results[1].error_message != ""

    # API リクエストが 1 件のみ（SKYMARK_T のみ送信）
    assert len(responses.calls) == 1, (
        f"API リクエストが 1 件のはず（全角は弾かれる）: {len(responses.calls)} 件"
    )

    # API リクエストの number パラメータに全角文字が含まれないこと
    sent_url = responses.calls[0].request.url
    assert "９" not in sent_url, f"全角文字が API リクエスト URL に含まれています: {sent_url}"
    assert SKYMARK_T in sent_url, f"SKYMARK_T が API リクエスト URL に含まれていません: {sent_url}"


@responses.activate
def test_check_batch_all_format_errors_no_api_call(mocker) -> None:  # type: ignore[no-untyped-def]
    """UT-017 補完: 全件形式エラーの場合 API リクエストが発生しない。"""
    mocker.patch("time.sleep")
    bad_inputs = ["T９234567890123", "T８765432109876"]  # 全て全角含む

    results = t_number_validator.check_batch(bad_inputs, "API_ID")

    assert len(results) == 2
    assert all(not r.is_valid for r in results)
    assert all(r.error_message for r in results)
    assert len(responses.calls) == 0  # API リクエスト 0 件


@responses.activate
def test_check_batch_mixed_format_errors_preserve_order(mocker) -> None:  # type: ignore[no-untyped-def]
    """UT-017 補完: 形式エラーと valid が混在しても入力順が保持される。

    入力: [valid1, bad, valid2] → [valid1の結果, badの形式エラー, valid2の結果]
    """
    mocker.patch("time.sleep")
    inputs = [VALID_T, "T９234567890123", VALID_T2]

    responses.add(
        responses.GET,
        NUM_URL,
        json={
            "count": "2",
            "announcement": [
                {
                    "registratedNumber": VALID_T,
                    "name": "A社",
                    "disposalDate": "",
                    "expireDate": "",
                },
                {
                    "registratedNumber": VALID_T2,
                    "name": "B社",
                    "disposalDate": "",
                    "expireDate": "",
                },
            ],
        },
        status=200,
    )

    results = t_number_validator.check_batch(inputs, "API_ID")

    assert len(results) == 3
    assert results[0].t_number == VALID_T
    assert results[1].t_number == "T９234567890123"
    assert results[2].t_number == VALID_T2

    assert results[0].is_valid is True
    assert results[1].is_valid is False
    assert results[1].error_message is not None
    assert results[2].is_valid is True

    # API リクエストは 1 件（VALID_T + VALID_T2 の 2 番号を 1 バッチで送信）
    assert len(responses.calls) == 1
    sent_url = responses.calls[0].request.url
    assert "９" not in sent_url  # 全角が API に渡っていない


# --------------------------------------------------------------------------- #
# XQ-003: credential_service.save_api_id / delete_api_id（keyring 呼び出し検証）
# --------------------------------------------------------------------------- #
def test_save_api_id_calls_keyring_set_password(mocker) -> None:  # type: ignore[no-untyped-def]
    """XQ-003: save_api_id が正しい service/username/値で keyring.set_password を呼ぶ。"""
    mock_set = mocker.patch("keyring.set_password")
    credential_service.save_api_id("MY_APP_ID_123")
    mock_set.assert_called_once_with(
        credential_service.KEYRING_SERVICE,
        credential_service.KEYRING_USERNAME,
        "MY_APP_ID_123",
    )


def test_delete_api_id_calls_keyring_delete_password(mocker) -> None:  # type: ignore[no-untyped-def]
    """XQ-003: delete_api_id が keyring.delete_password を呼ぶ（保存済みの場合）。"""
    mock_delete = mocker.patch("keyring.delete_password")
    credential_service.delete_api_id()
    mock_delete.assert_called_once_with(
        credential_service.KEYRING_SERVICE,
        credential_service.KEYRING_USERNAME,
    )


def test_delete_api_id_is_idempotent_when_not_saved(mocker) -> None:  # type: ignore[no-untyped-def]
    """XQ-003: 未保存の delete_api_id は例外を送出しない（冪等性）。"""
    mocker.patch(
        "keyring.delete_password",
        side_effect=keyring.errors.PasswordDeleteError("not found"),
    )
    # suppress で握りつぶされるため例外が出ないことを確認
    credential_service.delete_api_id()  # 例外が出なければ OK


# --------------------------------------------------------------------------- #
# keyring backend 不在時のフォールバック（2026-06-02 バグ修正）
# --------------------------------------------------------------------------- #
def test_save_api_id_returns_true_on_success(mocker, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    """save_api_id は成功時に True を返し、プロセス内フォールバックは None のまま。"""
    monkeypatch.setattr(credential_service, "_session_api_id", None)
    mocker.patch("keyring.set_password")
    result = credential_service.save_api_id("MY_APP_ID_123")
    assert result is True
    assert credential_service._session_api_id is None


def test_save_api_id_falls_back_on_no_keyring_error(mocker, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    """backend 不在（NoKeyringError）なら例外を出さず False を返し、フォールバックに退避。"""
    monkeypatch.setattr(credential_service, "_session_api_id", None)
    mocker.patch(
        "keyring.set_password",
        side_effect=keyring.errors.NoKeyringError("no backend"),
    )
    # 例外を送出しないこと
    result = credential_service.save_api_id("FALLBACK_ID")
    assert result is False
    assert credential_service._session_api_id == "FALLBACK_ID"


def test_get_api_id_returns_session_fallback_when_no_keyring(mocker, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    """keyring が NoKeyringError・環境変数なしのとき、get_api_id はフォールバック値を返す。"""
    monkeypatch.setattr(credential_service, "_session_api_id", None)
    monkeypatch.delenv(credential_service.ENV_VAR_NAME, raising=False)
    # save 時に backend 不在 → フォールバックへ退避
    mocker.patch(
        "keyring.set_password",
        side_effect=keyring.errors.NoKeyringError("no backend"),
    )
    assert credential_service.save_api_id("FALLBACK_ID") is False
    # 取得時も keyring backend 不在
    mocker.patch(
        "keyring.get_password",
        side_effect=keyring.errors.NoKeyringError("no backend"),
    )
    assert credential_service.get_api_id() == "FALLBACK_ID"


def test_delete_api_id_suppresses_no_keyring_error_and_clears_fallback(  # noqa: E501
    mocker, monkeypatch
) -> None:  # type: ignore[no-untyped-def]
    """delete_api_id は NoKeyringError でも例外を出さず、フォールバックを None にクリアする。"""
    monkeypatch.setattr(credential_service, "_session_api_id", "FALLBACK_ID")
    mocker.patch(
        "keyring.delete_password",
        side_effect=keyring.errors.NoKeyringError("no backend"),
    )
    # 例外を送出しないこと
    credential_service.delete_api_id()
    assert credential_service._session_api_id is None
