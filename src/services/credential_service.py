"""Application ID（NTA Web-API 認証キー）の保存・取得・削除・検証を担うサービス。

ADR-0001「Application ID 保存戦略」に従い、保存先は OS keyring（本番主経路）と
環境変数 NTA_API_ID（fallback・開発/CI 用）の 2 経路を扱う。
"""

from __future__ import annotations

import contextlib
import os

import keyring
import requests

from src.utils.constants import (
    API_TIMEOUT_SECONDS,
    NTA_API_BASE_URL,
    NTA_API_NUM_PATH,
    NTA_API_RESPONSE_TYPE,
    VALIDATION_TEST_T_NUMBER,
)
from src.utils.logger import get_logger

KEYRING_SERVICE: str = "accounting-assistant"
KEYRING_USERNAME: str = "nta-api-id"
ENV_VAR_NAME: str = "NTA_API_ID"

_logger = get_logger(__name__)

# keyring backend が無い環境（WSL/Linux で Secret Service が無い等）向けの
# プロセス内（起動中のみ有効）フォールバック。アプリ終了で失われる。
_session_api_id: str | None = None


def get_api_id() -> str | None:
    """Application ID を keyring → プロセス内フォールバック → 環境変数 NTA_API_ID の順で取得する。

    いずれにも値が無い場合は `None` を返す。プロセス内フォールバックは keyring backend が
    無い環境で `save_api_id()` が退避した値（起動中のみ有効）。

    Returns:
        Application ID 文字列、または未設定の場合は `None`。
    """
    try:
        value = keyring.get_password(KEYRING_SERVICE, KEYRING_USERNAME)
    except keyring.errors.KeyringError as exc:
        # keyring 自体が利用できない環境（CI 等）では fallback に進む
        _logger.warning("keyring lookup failed: %s", exc)
        value = None

    if value:
        return value

    if _session_api_id:
        return _session_api_id

    env_value = os.environ.get(ENV_VAR_NAME)
    if env_value:
        return env_value

    return None


def save_api_id(api_id: str) -> bool:
    """Application ID を OS keyring に保存する。

    keyring backend が無い環境ではクラッシュさせず、プロセス内フォールバック
    （起動中のみ有効）に退避する。

    Args:
        api_id: 保存する Application ID 文字列。

    Returns:
        True : keyring に保存成功（永続化された）。
        False: backend 不在のためプロセス内のみ保持（永続化されず、アプリ終了で失われる）。
    """
    global _session_api_id
    try:
        keyring.set_password(KEYRING_SERVICE, KEYRING_USERNAME, api_id)
    except keyring.errors.KeyringError as exc:
        # backend 不在環境ではプロセス内フォールバックに退避（クラッシュさせない）
        _logger.warning("keyring save failed, falling back to in-process store: %s", exc)
        _session_api_id = api_id
        return False

    _session_api_id = None
    return True


def delete_api_id() -> None:
    """保存済みの Application ID を keyring から削除し、プロセス内フォールバックもクリアする。

    エントリが存在しない場合でも、また keyring backend 不在環境でも例外を送出せず、
    無音で完了する。
    """
    global _session_api_id
    # 削除済み・未保存・backend 不在いずれも冪等扱い（クラッシュさせない）
    with contextlib.suppress(keyring.errors.KeyringError):
        keyring.delete_password(KEYRING_SERVICE, KEYRING_USERNAME)
    _session_api_id = None


def validate_api_id(api_id: str) -> tuple[bool, str]:
    """Application ID の有効性を国税庁 API へのテスト呼び出しで検証する。

    接続テスト専用の T 番号 `VALIDATION_TEST_T_NUMBER`（`T9234567890123`・実在しない
    が形式・チェックデジットは正常）で `/1/num` を 1 件叩き、HTTP ステータスで判定する。

    ⚠ 本関数は `validate_format()`（チェックデジット検証）を経由せず、直接 API を
    呼び出す（詳細設計書 §2.9）。実 API はチェックデジットを検証しないため、接続確認は
    形式チェックをバイパスして疎通のみを判定する設計とする。

    HTTP 200（`count` 値に関わらず）は ID 受理と見なし `(True, "")` を返す。401/403 は
    ID 無効、429 は混雑、接続不能/タイムアウトはネットワーク不調としてそれぞれユーザー
    向けメッセージ付きで `(False, msg)` を返す。

    Returns:
        (True, "")    : 有効（接続成功・HTTP 200）
        (False, msg)  : 無効（ユーザー向けエラーメッセージ付き）
    """
    url = f"{NTA_API_BASE_URL}{NTA_API_NUM_PATH}"
    try:
        response = requests.get(
            url,
            params={
                "id": api_id,
                "number": VALIDATION_TEST_T_NUMBER,
                "type": NTA_API_RESPONSE_TYPE,
            },
            timeout=API_TIMEOUT_SECONDS,
        )
    except requests.Timeout:
        return (
            False,
            "国税庁サーバーへの接続がタイムアウトしました。時間をおいて再度お試しください。",
        )
    except requests.RequestException:
        return (
            False,
            "国税庁サーバーに接続できませんでした。インターネット接続をご確認ください。",
        )

    if response.status_code in (401, 403):
        return (False, "Application ID が無効か、利用が停止されています。IDをご確認ください。")
    if response.status_code == 429:
        return (False, "国税庁サーバーが混雑しています。しばらく経ってから再度お試しください。")
    if response.status_code == 200:
        # 認証成立（実在しないテスト番号のため count="0" が返るのが正常系）
        return (True, "")

    # その他のステータス（4xx CSV エラー等）は接続不調として扱う
    return (False, "国税庁サーバーへの接続確認に失敗しました。時間をおいて再度お試しください。")
