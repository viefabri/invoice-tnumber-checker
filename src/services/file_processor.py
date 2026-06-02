"""アップロードファイル（Excel / CSV）からの T 番号抽出サービス。

詳細設計書 §2.6 に従う。XLSX の XXE 攻撃対策として `defusedxml` を有効化する。
Streamlit 非依存（純 Python）を保つため、第 1 引数の型は `Any`。
"""

from __future__ import annotations

from io import StringIO
from typing import Any

import defusedxml  # noqa: F401  XXE 対策（下の defuse_stdlib() で有効化）
import pandas as pd
from defusedxml import defuse_stdlib

from src.utils.constants import MAX_BATCH_SIZE
from src.utils.exceptions import FileProcessError, TooManyItemsError

# openpyxl が内部利用する標準 XML パーサを安全版に差し替える（XXE 防止）
defuse_stdlib()


def load_file(uploaded_file: Any) -> tuple[pd.DataFrame, list[str]]:
    """Excel / CSV をパースし、DataFrame とシート名一覧を返す。

    拡張子（`.name`）で Excel / CSV を判別する。CSV の場合シート名は空リスト。

    Args:
        uploaded_file: `st.file_uploader` 由来のファイルライクオブジェクト
            （`.name` 属性と read 可能なバイトストリームを持つ想定）。

    Returns:
        (先頭シート/CSV の DataFrame, シート名一覧) のタプル。

    Raises:
        FileProcessError: 未対応拡張子・パース失敗時。
    """
    filename = getattr(uploaded_file, "name", "")
    lower = filename.lower()
    try:
        if lower.endswith((".xlsx", ".xls")):
            excel = pd.ExcelFile(uploaded_file, engine="openpyxl")
            sheet_names = list(excel.sheet_names)
            df = excel.parse(sheet_names[0], header=None, dtype=str)
            return (df, sheet_names)
        if lower.endswith(".csv"):
            return (_read_csv_with_fallback(uploaded_file), [])
    except (TooManyItemsError, FileProcessError):
        raise
    except Exception as exc:  # noqa: BLE001  pandas/openpyxl の多様な例外を一括変換
        raise FileProcessError(f"ファイルの読み込みに失敗しました: {exc}") from exc

    raise FileProcessError("対応していないファイル形式です。Excel(.xlsx) か CSV をご利用ください。")


def _read_csv_with_fallback(uploaded_file: Any) -> pd.DataFrame:
    """CSV を文字コードを順に試して読み込む。

    日本語 Windows 環境の Excel が出力する CSV は CP932（Shift-JIS 系）が多いため、
    BOM 付き UTF-8 → UTF-8 → CP932 の順にデコードを試行する。生バイト列を読み出して
    自前でデコードすることで、ファイルライクオブジェクトの種類に依存せず確実に
    文字コードを切り替える（pandas の encoding 引数は file-like 種別により挙動が
    安定しないため避ける）。

    Args:
        uploaded_file: `.read()` 可能なファイルライクオブジェクト。

    Returns:
        読み込んだ DataFrame（`header=None` / `dtype=str`）。

    Raises:
        FileProcessError: いずれの文字コードでもデコードできなかった場合。
    """
    raw = uploaded_file.read()
    if isinstance(raw, str):
        # 既にテキストとして読めた場合（テキストモードの file-like）はそのまま使う
        return pd.read_csv(StringIO(raw), header=None, dtype=str)

    for encoding in ("utf-8-sig", "utf-8", "cp932"):
        try:
            text = raw.decode(encoding)
        except UnicodeDecodeError:
            continue
        return pd.read_csv(StringIO(text), header=None, dtype=str)

    raise FileProcessError(
        "文字コードを判定できませんでした。"
        "UTF-8 または Shift-JIS（Excel 既定）の CSV をご利用ください。"
    )


def extract_t_numbers(df: pd.DataFrame, column: str, has_header: bool) -> list[str]:
    """DataFrame から T 番号列を抽出し、500 件制限チェックを行う。

    Args:
        df: 入力 DataFrame（`header=None` で読み込まれている前提）。
        column: 抽出対象の列。ヘッダーあり時は列名、なし時は 0 始まりの列番号文字列。
        has_header: 1 行目をヘッダーとして扱うか否か。

    Returns:
        抽出された T 番号文字列のリスト（空セルは除外）。

    Raises:
        FileProcessError: 指定列が存在しない場合。
        TooManyItemsError: 抽出件数が `MAX_BATCH_SIZE`（500）を超えた場合。
    """
    series = _select_column(df, column, has_header)

    values: list[str] = []
    for raw in series.tolist():
        if raw is None:
            continue
        text = str(raw).strip()
        if text and text.lower() != "nan":
            values.append(text)

    if len(values) > MAX_BATCH_SIZE:
        raise TooManyItemsError(
            f"一度に処理できるのは {MAX_BATCH_SIZE} 件までです"
            f"（{len(values)} 件が指定されました）。"
        )
    return values


def _select_column(df: pd.DataFrame, column: str, has_header: bool) -> pd.Series:
    """ヘッダー有無に応じて対象列を `pd.Series` で返す。"""
    if has_header:
        header_row = df.iloc[0].tolist()
        if column not in [str(c) for c in header_row]:
            raise FileProcessError(f"列『{column}』が見つかりませんでした。")
        col_index = [str(c) for c in header_row].index(column)
        return df.iloc[1:, col_index]

    try:
        col_index = int(column)
    except ValueError as exc:
        raise FileProcessError(f"列番号『{column}』が不正です。") from exc
    if col_index < 0 or col_index >= df.shape[1]:
        raise FileProcessError(f"列番号 {col_index} は範囲外です。")
    return df.iloc[:, col_index]
