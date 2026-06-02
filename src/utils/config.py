"""アプリ設定（パス解決）。

詳細設計書 §2.10 に従う。`get_db_path()` / `get_archive_dir()` で永続化先パスを
解決し、`check_db_location()` で Windows UNC パス（ネットワークドライブ）を検出して
警告メッセージを返す。`st.warning()` の呼び出しは UI 層が担い、本モジュールは純 Python
を保つ（CLAUDE.md 分離原則）。
"""

from __future__ import annotations

from pathlib import Path


def get_db_path() -> Path:
    """SQLite DB ファイルのパスを返す。

    Returns:
        デフォルトの DB パス（`data/history.db`）。
    """
    return Path("data/history.db")


def get_archive_dir() -> Path:
    """アーカイブ CSV の保存ディレクトリパスを返す。

    Returns:
        デフォルトのアーカイブディレクトリ（`data/archives`）。
    """
    return Path("data/archives")


def check_db_location(db_path: Path) -> str | None:
    """DB ファイルパスがローカルドライブか確認し、ネットワークパスなら警告文を返す。

    Windows UNC パス（`\\\\server\\share` 形式）を検出した場合に、ユーザー向け
    警告メッセージ文字列を返す。問題なければ `None` を返す。処理は継続し強制終了はしない。

    分離原則（CLAUDE.md）により utils は純 Python を保つ。`st.warning()` の呼び出しは
    行わず、戻り値（メッセージ）を UI 層（Step 2）が受け取って表示する契約とする。

    Args:
        db_path: 検査対象の DB ファイルパス。

    Returns:
        ネットワークパス検出時は警告メッセージ文字列、問題なければ `None`。
    """
    if str(db_path).startswith("\\\\"):
        return (
            "DB の保存先がネットワークドライブ（共有フォルダ）に見えます。"
            "データ破損を防ぐため、ローカルドライブ（C: ドライブ等）での利用を推奨します。"
        )
    return None
