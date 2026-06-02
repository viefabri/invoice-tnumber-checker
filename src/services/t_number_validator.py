"""T番号フォーマット検証と国税庁 API 呼び出しを担うサービス。

形式チェック（T+13桁）＋モジュラス9チェックデジット検証をローカルで行い、
不正値を国税庁 API へ送る前に弾く。API 応答は成功=JSON / エラー=CSV の二系統で
パースする（API_specification.md §1.5）。
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from datetime import date, datetime

import requests

from src.models import CheckResult
from src.utils.constants import (
    API_INTERVAL_SECONDS,
    API_MAX_NUMBERS_PER_REQUEST,
    API_TIMEOUT_SECONDS,
    NTA_API_BASE_URL,
    NTA_API_NUM_PATH,
    NTA_API_RESPONSE_TYPE,
    T_NUMBER_PATTERN,
)
from src.utils.exceptions import (
    ApiError,
    InvalidApiKeyError,
    MaintenanceError,
    RateLimitError,
)
from src.utils.logger import get_logger

_T_NUMBER_RE = re.compile(T_NUMBER_PATTERN)
_logger = get_logger(__name__)


def normalize(t_number: str) -> str:
    """先頭 T 抜きの 13 桁数字を `T+13桁` に正規化する。

    前後の空白を除去し、先頭が数字のみで 13 桁の場合は `T` を補完する。

    Args:
        t_number: 入力文字列（前後空白可・`T` プレフィックス有無いずれも可）。

    Returns:
        正規化済み T 番号文字列。
    """
    stripped = t_number.strip()
    # isdigit() は全角数字（０-９）でも True を返す。ASCII 数字のみ T プレフィックスを補完する。
    if stripped.isascii() and stripped.isdigit() and len(stripped) == 13:
        return f"T{stripped}"
    return stripped


def _validate_checkdigit(t_number: str) -> bool:
    """モジュラス9アルゴリズムでチェックデジットを検証する。

    `T` + 13 桁の数字を前提とする（形式チェック通過後に呼ぶこと）。
    API_specification.md §2.1 / 国税庁公式仕様に準拠:
      検査用数字 P_1 = 9 − ( Σ(P_n × Q_n) mod 9 )
      Q_n = n が奇数（最下位=1桁目）→ 1 / n が偶数 → 2

    実 API 検証: T7010801019529（スカイマーク・HTTP 200 登録済み）で
      odd_sum(×1)=25, even_sum(×2)=22, remainder=2, expected=7 → 検査数字 7 と一致。

    Returns:
        True = チェックデジット正常 / False = 不正。
    """
    digits = t_number[1:]  # 先頭の "T" を除いた 13 桁
    check_digit = int(digits[0])
    base = digits[1:]  # 残り 12 桁

    # 最下位から奇数位置（1,3,...,11）の和 × 1 ＋ 偶数位置（2,4,...,12）の和 × 2
    odd_sum = sum(int(base[-i]) for i in range(1, 13, 2))
    even_sum = sum(int(base[-i]) for i in range(2, 13, 2)) * 2

    remainder = (odd_sum + even_sum) % 9
    expected = 9 - remainder if remainder != 0 else 9
    return check_digit == expected


def validate_format(t_number: str) -> tuple[bool, str]:
    """T 番号の形式（`T` + 数字 13 桁）とチェックデジットを検証する。

    Args:
        t_number: 検証対象の文字列。正規化後の値を渡すこと。

    Returns:
        (True, "")     : 形式・チェックデジットともに OK
        (False, msg)   : NG（ユーザー向けエラーメッセージ）
    """
    if not t_number:
        return (False, "T番号が入力されていません。")
    if not _T_NUMBER_RE.match(t_number):
        return (False, "T番号は『T』の後ろに数字13桁を入力してください。例: T1234567890123")
    if not _validate_checkdigit(t_number):
        return (False, "T番号の数字が正しくありません。入力内容をご確認ください。")
    return (True, "")


def _parse_csv_error(response: requests.Response) -> tuple[str, str]:
    """CSV エラー応答本文から `(code, message)` を取り出す（§1.5）。

    本文形式は `エラーコード,エラーメッセージ`。カンマが無い場合は code を
    `"unknown"`、message を本文全体として返す。
    """
    parts = response.text.strip().split(",", 1)
    code = parts[0] if parts and parts[0] else "unknown"
    message = parts[1] if len(parts) > 1 else response.text.strip()
    return code, message


def _parse_response(response: requests.Response) -> dict:
    """API レスポンスをパースする（成功=JSON / エラー=CSV）。

    Content-Type を確認し、JSON 以外（CSV エラー応答）は `code,message` を保持した
    `ApiError` を送出する（API_specification.md §1.5）。

    Raises:
        ApiError: CSV 形式のエラー応答、または JSON パースに失敗した場合。
            CSV 由来の場合は `api_code` にエラーコードを保持する。
    """
    content_type = response.headers.get("Content-Type", "")
    if "json" in content_type.lower():
        try:
            return response.json()
        except ValueError as exc:
            # Content-Type は JSON だが本文が壊れている（json.JSONDecodeError は
            # ValueError サブクラス）。check_single/check_batch の requests 例外
            # ハンドラを素通りして伝播しないよう ApiError に変換する。
            raise ApiError(f"APIレスポンスのJSONパースに失敗しました: {exc}") from exc

    # CSV 形式エラー応答: "エラーコード,エラーメッセージ"
    code, message = _parse_csv_error(response)
    raise ApiError(f"[{code}] {message}", api_code=code)


def _raise_for_status(response: requests.Response) -> None:
    """HTTP ステータスをアプリ例外へマッピングする。

    401/403/429/503 は専用例外を送出し、CSV body の `code` も保持する
    （API_specification.md §1.5 のステータス対応表）。
    """
    status = response.status_code
    if status not in (401, 403, 429, 503):
        return

    code, _ = _parse_csv_error(response)
    if status in (401, 403):
        raise InvalidApiKeyError(f"Application ID が無効です（HTTP {status}）。", api_code=code)
    if status == 429:
        raise RateLimitError("国税庁サーバーが混雑しています（HTTP 429）。", api_code=code)
    raise MaintenanceError("国税庁サーバーがメンテナンス中です（HTTP 503）。", api_code=code)


def _parse_date(value: str | None) -> date | None:
    """`YYYY-MM-DD` 文字列を `date` へ変換する。空・不正値は `None`。"""
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def _extract_company_name(record: dict) -> str | None:
    """announcement 1 件から事業者名を取り出す（§1.6 の優先順位）。

    法人は `name`、個人事業主は空のことがあり `tradeName` / `popularName_previousName`
    / `kana` の順で最初の非空値を採用する。
    """
    for key in ("name", "tradeName", "popularName_previousName", "kana"):
        value = record.get(key)
        if value:
            return value
    return None


def _build_result(
    t_number: str,
    record: dict | None,
    reference_date: date | None,
) -> CheckResult:
    """API の announcement 1 件から `CheckResult` を構築する（§1.6 有効性判定）。

    `record` が `None`（announcement に突合エントリ無し）の場合は未登録として
    `is_valid=False` を返す。`disposalDate` / `expireDate` は実 API が空文字 `""`
    を返すため、空文字（=取消/失効なし）と日付値（=取消/失効あり）を区別する。
    """
    if record is None:
        # announcement に突合エントリが無い = 未登録
        return CheckResult(
            t_number=t_number,
            is_valid=False,
            reference_date=reference_date,
            checked_at=datetime.now(),
        )

    disposal = _parse_date(record.get("disposalDate"))
    expire = _parse_date(record.get("expireDate"))
    # 取消日・失効日のいずれにも日付が入っていなければ有効
    is_valid = disposal is None and expire is None
    return CheckResult(
        t_number=t_number,
        is_valid=is_valid,
        reference_date=reference_date,
        company_name=_extract_company_name(record),
        registration_date=_parse_date(record.get("registrationDate")),
        disposal_date=disposal,
        expire_date=expire,
        checked_at=datetime.now(),
    )


def _call_api(
    t_numbers: list[str],
    api_id: str,
    reference_date: date | None,
) -> dict:
    """最大 10 件の T 番号を 1 リクエストで照合し、パース済み JSON を返す。

    `/1/num` エンドポイントに `id`・`number`（T を含む 14 文字をカンマ連結）・
    `type=21`（JSON）をクエリで渡す（API_specification.md §1.3）。

    Raises:
        InvalidApiKeyError / RateLimitError / MaintenanceError: HTTP ステータス由来。
        ApiError: CSV エラー応答（code,message を保持）。
    """
    url = f"{NTA_API_BASE_URL}{NTA_API_NUM_PATH}"
    params: dict[str, str] = {
        "id": api_id,
        "number": ",".join(t_numbers),  # T を含む 14 文字をカンマ連結
        "type": NTA_API_RESPONSE_TYPE,  # 21=JSON
    }
    if reference_date is not None:
        # 現行 API は referenceDate を実質無視するが、将来対応を見越して送信する。
        params["referenceDate"] = reference_date.isoformat()

    response = requests.get(url, params=params, timeout=API_TIMEOUT_SECONDS)
    _raise_for_status(response)
    return _parse_response(response)


def check_single(
    t_number: str,
    api_id: str,
    reference_date: date | None = None,
) -> CheckResult:
    """国税庁 API を呼び出して 1 件の T 番号を検証する。

    タイムアウト・通信エラー時は `CheckResult(is_valid=False, error_message=...)` を返す。
    401/403 は `InvalidApiKeyError`、429 は `RateLimitError` を送出する。

    Args:
        t_number: 正規化済み T 番号。
        api_id: 国税庁 Web-API の Application ID。
        reference_date: 照合基準日（`None` = 当日）。

    Returns:
        検証結果を表す `CheckResult`。

    Raises:
        InvalidApiKeyError: Application ID が無効（HTTP 401/403）。
        RateLimitError: レート制限超過（HTTP 429）。
        MaintenanceError: 国税庁サーバーメンテナンス中（HTTP 503）。
        ApiError: CSV エラー応答・API エラーコード・JSON パース失敗（上記の基底）。
    """
    try:
        data = _call_api([t_number], api_id, reference_date)
    except requests.Timeout:
        return _error_result(
            t_number, "国税庁サーバーへの接続がタイムアウトしました。", reference_date
        )
    except requests.RequestException:
        return _error_result(t_number, "国税庁サーバーに接続できませんでした。", reference_date)

    # 返却された announcement を入力 T 番号と突合する（registratedNumber 一致のみ採用）。
    record = _match_announcement(data, t_number)
    return _build_result(t_number, record, reference_date)


def _error_result(
    t_number: str,
    message: str,
    reference_date: date | None = None,
) -> CheckResult:
    """通信エラー等を `CheckResult` に変換する。"""
    return CheckResult(
        t_number=t_number,
        is_valid=False,
        company_name=None,
        registration_date=None,
        disposal_date=None,
        expire_date=None,
        error_message=message,
        checked_at=datetime.now(),
        reference_date=reference_date,
    )


def _reconstruct_results(
    total: int,
    format_error_at: dict[int, CheckResult],
    valid_indices: list[int],
    api_results: list[CheckResult],
) -> list[CheckResult]:
    """入力順を維持して形式エラーと API 結果を合成した `list[CheckResult]` を返す。

    Args:
        total: 入力 T 番号の総件数。
        format_error_at: 形式 NG の入力インデックスと対応する `CheckResult` の辞書。
        valid_indices: API に送った入力インデックスのリスト（valid_indices[i] の番号は
            api_results[i] に対応する）。
        api_results: API 呼び出し（またはエラー処理）で得た結果リスト（valid_indices と
            同じ長さを想定。中断時は短くなることがある）。

    Returns:
        入力インデックス 0..total-1 の順に並んだ `CheckResult` リスト。
        API 結果が取得済みでない（中断時の未処理件）インデックスはスキップされるため、
        中断時は len(result) < total となる（データ保全方針に従い処理済み分のみ返す）。
    """
    # API 結果を valid_indices で逆引きできるよう辞書化する
    api_by_input_idx: dict[int, CheckResult] = {
        valid_indices[j]: api_results[j] for j in range(min(len(valid_indices), len(api_results)))
    }
    out: list[CheckResult] = []
    for i in range(total):
        if i in format_error_at:
            out.append(format_error_at[i])
        elif i in api_by_input_idx:
            out.append(api_by_input_idx[i])
        # API 結果が未到達（中断時の未処理インデックス）はスキップ
    return out


def check_batch(
    t_numbers: list[str],
    api_id: str,
    reference_date: date | None = None,
    progress_callback: Callable[[int, int], None] | None = None,
) -> list[CheckResult]:
    """複数 T 番号を 10 件ずつバッチで照合する（バッチ間 1.0 秒ウェイト）。

    各入力に対して normalize → validate_format を適用し、形式不正（全角 T 番号等）は
    API に送らずエラー結果（F-001-02-a「形式不正を事前に弾く」）として返す。
    形式 OK の番号のみを 10 件カンマ連結で API に送信する。

    `RateLimitError` 発生時は、それまでに処理済みの結果を例外に積んで再送出する
    （API_specification.md §1.7 のデータ保全方針）。

    Args:
        t_numbers: T 番号リスト（正規化前の生値でも受け付ける）。
        api_id: 国税庁 Web-API の Application ID。
        reference_date: 照合基準日（`None` = 当日）。
        progress_callback: `(current_batch_number, total_batches)` を受け取る進捗
            通知関数。`current_batch_number` は 1 始まりのバッチ番号、`total_batches`
            は総バッチ数。total は全入力件数（形式 NG 含む）ベース。

    Returns:
        各入力に対応する `CheckResult` のリスト（入力順）。形式 NG の番号も
        `is_valid=False / error_message=形式エラーメッセージ` として含まれる。

    バッチ単体の `ApiError`（CSV エラー応答・API エラーコード）は致命ではないため、
    当該バッチ各件を `CheckResult(error_message=...)` 化して処理を継続する。一方
    `InvalidApiKeyError` / `MaintenanceError` は致命のため中断し、それまでの結果を
    `processed_results` に積んで再送出する（`RateLimitError` と同様にデータ保全）。

    Raises:
        RateLimitError: 429 受信時。`processed_results` に中断時点までの結果を保持。
        InvalidApiKeyError / MaintenanceError: それぞれの HTTP ステータス由来。
            いずれも `processed_results` に中断時点までの結果を保持して再送出。
    """
    results: list[CheckResult] = []
    total = len(t_numbers)
    if total == 0:
        return results

    # --- 形式ゲート: normalize → validate_format で事前振り分け ---
    # 形式 OK → API バッチ送信リスト、形式 NG → 即時エラー結果として results に挿入する。
    # 入力順インデックス付きで管理し、最終的に入力順の結果リストを組み立てる。
    format_error_at: dict[int, CheckResult] = {}  # {入力インデックス: エラー結果}
    valid_indices: list[int] = []  # API に送るインデックス
    normalized_numbers: list[str] = []  # valid_indices に対応する正規化済み番号

    for idx, raw in enumerate(t_numbers):
        normed = normalize(raw)
        ok, msg = validate_format(normed)
        if ok:
            valid_indices.append(idx)
            normalized_numbers.append(normed)
        else:
            # 形式 NG: API に送らずエラー結果を生成（単票パスと同等の扱い）
            format_error_at[idx] = _error_result(normed if normed else raw, msg, reference_date)

    # API に送る件数が 0 の場合はバッチリクエストなし・進捗コールバックは total=0 扱いを避けるため
    # 呼び出さない（全件形式エラー）。入力順に形式エラー結果を詰めて返す。
    if not normalized_numbers:
        return [format_error_at[i] for i in range(total)]

    # --- バッチ分割・API 呼び出し ---
    batches = [
        normalized_numbers[i : i + API_MAX_NUMBERS_PER_REQUEST]
        for i in range(0, len(normalized_numbers), API_MAX_NUMBERS_PER_REQUEST)
    ]
    total_batches = len(batches)

    # API 呼び出し結果を valid_indices 順に蓄積する一時リスト
    api_results: list[CheckResult] = []

    for batch_index, batch in enumerate(batches):
        if batch_index > 0:
            time.sleep(API_INTERVAL_SECONDS)
        try:
            data = _call_api(batch, api_id, reference_date)
        except RateLimitError as exc:
            # 中断時点までの結果を入力順に再構築して引き継ぐ
            partial = _reconstruct_results(total, format_error_at, valid_indices, api_results)
            raise RateLimitError(str(exc), processed_results=partial) from exc
        except (InvalidApiKeyError, MaintenanceError) as exc:
            # 致命エラー。中断時点までの結果を入力順に再構築して再送出（データ保全）
            exc.processed_results = _reconstruct_results(
                total, format_error_at, valid_indices, api_results
            )
            raise
        except ApiError:
            # バッチ単体のエラー（CSV エラー応答・API エラーコード）は致命でないため、
            # 当該バッチ各件をエラー結果化して処理を継続する（入力順を維持）
            api_results.extend(
                _error_result(num, "このグループの照合中にエラーが発生しました。", reference_date)
                for num in batch
            )
        except requests.Timeout:
            api_results.extend(
                _error_result(num, "国税庁サーバーへの接続がタイムアウトしました。", reference_date)
                for num in batch
            )
        except requests.RequestException:
            api_results.extend(
                _error_result(num, "国税庁サーバーに接続できませんでした。", reference_date)
                for num in batch
            )
        else:
            api_results.extend(_match_batch_results(batch, data, reference_date))

        if progress_callback is not None:
            progress_callback(batch_index + 1, total_batches)

    # --- 入力順に結果を組み立てて返す ---
    return _reconstruct_results(total, format_error_at, valid_indices, api_results)


def _index_announcement(data: dict) -> dict[str, dict]:
    """応答の announcement を `registratedNumber` 文字列でインデックス化する。

    実 API のフィールド名は `registratedNumber`（typo だが正式名・§1.5）。
    同一番号が複数現れた場合は最初のエントリを採用する。
    """
    by_number: dict[str, dict] = {}
    for record in data.get("announcement") or []:
        number = record.get("registratedNumber")
        if number and number not in by_number:
            by_number[number] = record
    return by_number


def _match_announcement(data: dict, t_number: str) -> dict | None:
    """単件応答から入力 T 番号に一致する announcement エントリを返す。"""
    return _index_announcement(data).get(t_number)


def _match_batch_results(
    batch: list[str],
    data: dict,
    reference_date: date | None,
) -> list[CheckResult]:
    """バッチ応答の announcement を入力 T 番号ごとに突き合わせる（入力順を維持）。

    `registratedNumber` で突合し、announcement に現れない入力は未登録
    （`_build_result(record=None)`）として扱う。
    """
    by_number = _index_announcement(data)
    return [_build_result(num, by_number.get(num), reference_date) for num in batch]
