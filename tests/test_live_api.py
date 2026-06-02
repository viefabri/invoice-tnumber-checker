"""実 API スモークテスト（gating 付き）。

NTA_API_ID 環境変数が設定されていない場合は全テストをスキップする。
通常の pytest / CI では自動的にスキップされ、.env を注入した環境でのみ実行される。

実行方法（秘密注入後）:
    set -a; . ./.env; set +a
    uv run pytest tests/test_live_api.py -v

注意:
- 実 API を叩くため、NTA_API_ID は秘密情報である。テスト出力・assert メッセージ等に
  api_id の値を含めないこと。
- 参照する公表情報（スカイマーク登録番号・登録日等）は国税庁の公表データに基づく。
"""

from __future__ import annotations

import os
from datetime import date

import pytest

from src.services import credential_service, t_number_validator

# ---------------------------------------------------------------------------
# gating: NTA_API_ID 未設定なら全テストをスキップ
# ---------------------------------------------------------------------------
_LIVE_API_REASON = "live API: NTA_API_ID 未設定（.env を注入してから実行）"
_HAS_API_ID = bool(os.environ.get("NTA_API_ID"))

pytestmark = pytest.mark.skipif(not _HAS_API_ID, reason=_LIVE_API_REASON)

# ---------------------------------------------------------------------------
# 公表済み情報（国税庁 公表サイト）
# ---------------------------------------------------------------------------
SKYMARK_T = "T7010801019529"  # スカイマーク株式会社の登録番号（公表済み）

# 国税庁公表時点の正式名称（2023-10-01 登録時の実測値: 「スカイマーク株式会社」）。
# 将来、国税庁公表データで法人名称表記が変更された場合はここも更新すること。
SKYMARK_COMPANY_NAME = "スカイマーク株式会社"

# キーワード包含検証用（完全一致が失敗した際の診断補助として保持）
SKYMARK_COMPANY_KEYWORD = "スカイマーク"

SKYMARK_REGISTRATION_DATE = date(2023, 10, 1)  # 登録日（公表済み）

# 形式・チェックデジット正常・未登録想定（announcement に現れないはず）
VALID_FORMAT_UNREGISTERED_T = "T9234567890123"


# ---------------------------------------------------------------------------
# 共通ヘルパー
# ---------------------------------------------------------------------------
def _get_api_id() -> str:
    """環境変数 NTA_API_ID を credential_service 経由で取得する。

    Returns:
        Application ID 文字列。

    Raises:
        pytest.skip: api_id が取得できない場合（gating で弾かれていない場合の保護）。
    """
    api_id = credential_service.get_api_id()
    if not api_id:
        pytest.skip("api_id が取得できませんでした（gating でスキップされるはずでした）")
    return api_id


# ---------------------------------------------------------------------------
# 実 API スモークテスト
# ---------------------------------------------------------------------------
class TestLiveApiSmoke:
    """実 API を叩くスモークテスト群。NTA_API_ID 必須。"""

    def test_validate_api_id_returns_true(self) -> None:
        """validate_api_id(get_api_id()) が (True, "") を返すこと。

        接続テスト用番号（T9234567890123）で HTTP 200 が返り認証成立を確認する。
        """
        api_id = _get_api_id()
        ok, msg = credential_service.validate_api_id(api_id)
        assert ok is True, f"API 接続確認失敗: {msg}"
        assert msg == ""

    def test_check_single_skymark_is_valid(self) -> None:
        """スカイマーク（登録済み）が is_valid=True で返ること。

        - is_valid が True
        - company_name が SKYMARK_COMPANY_NAME と完全一致（国税庁公表の正式名称）
        - registration_date が date(2023, 10, 1)（公表情報）
        - disposal_date が None（取消なし）

        【診断ガイド】このテストが失敗した場合:
          - error_message が None でない → ネットワーク不調（タイムアウト/接続失敗）の可能性。
            .env を確認し、再実行してください。
          - error_message が None かつ is_valid=False → API 仕様変更または登録取消の可能性。
            国税庁公表サイトでスカイマークの登録状況を確認してください。
          - is_valid=True だが company_name が不一致 → 国税庁が法人名称表記を変更した可能性。
            SKYMARK_COMPANY_NAME 定数を最新の公表名称に更新してください。
        """
        api_id = _get_api_id()
        result = t_number_validator.check_single(SKYMARK_T, api_id)

        # is_valid チェック（error_message を診断情報として表示）
        assert result.is_valid is True, (
            f"スカイマーク（公表済み）が is_valid=False になりました。"
            f" is_valid={result.is_valid!r}, company_name={result.company_name!r},"
            f" error_message={result.error_message!r}。"
            f" error_message が None なら API 仕様変更/取消の疑いあり。"
            f" None でなければネットワーク不調（タイムアウト/接続失敗）の可能性。"
        )
        assert result.company_name is not None, (
            f"company_name が None（公表済み事業者のはず）。"
            f" is_valid={result.is_valid!r}, error_message={result.error_message!r}"
        )
        # 完全一致で公表名称を検証（M1対応）。
        # 国税庁が法人名称表記を変更した場合は SKYMARK_COMPANY_NAME 定数を更新すること。
        assert result.company_name == SKYMARK_COMPANY_NAME, (
            f"company_name の期待値（国税庁公表の正式名称）: {SKYMARK_COMPANY_NAME!r},"
            f" 実際: {result.company_name!r}。"
            f" 法人名称変更の場合は SKYMARK_COMPANY_NAME 定数を更新してください。"
        )
        assert result.registration_date == SKYMARK_REGISTRATION_DATE, (
            f"registration_date の期待値: {SKYMARK_REGISTRATION_DATE},"
            f" 実際: {result.registration_date}。"
            f" is_valid={result.is_valid!r}, error_message={result.error_message!r}"
        )
        assert result.disposal_date is None, (
            f"disposal_date が None でない（取消されている可能性）: {result.disposal_date}"
        )

    def test_check_single_unregistered_returns_invalid(self) -> None:
        """形式・チェックデジット正常・未登録番号が例外でなく is_valid=False で返ること。

        announcement に現れない番号は正常に「未登録」として結果が返ることを確認する。
        """
        api_id = _get_api_id()
        result = t_number_validator.check_single(VALID_FORMAT_UNREGISTERED_T, api_id)

        assert result.is_valid is False, (
            f"未登録想定番号 {VALID_FORMAT_UNREGISTERED_T} が is_valid=True になりました。"
            f"（実際に登録された場合はテストデータを変更してください）"
        )
        # 例外ではなく結果オブジェクトで返ること（error_message は None が正常）
        assert result.error_message is None, (
            f"未登録番号の照会でエラーが発生しました: {result.error_message!r}"
        )

    def test_check_batch_two_numbers_order_and_validity(self) -> None:
        """check_batch に 2 件投入し、長さ・順序・valid/invalid・詳細フィールドが正しいこと。

        - 返却リストの長さが 2
        - 入力順が保持される（results[0].t_number == SKYMARK_T）
        - 1 件目（スカイマーク）が is_valid=True かつ company_name・registration_date が正値
        - 2 件目（未登録想定）が is_valid=False

        batch 経路（_match_batch_results → _build_result）でのフィールドマッピングを
        単票テストと独立して live で直接確認する（M2 対応）。

        【診断ガイド】このテストが失敗した場合:
          - error_message が None でない → ネットワーク不調（タイムアウト/接続失敗）の可能性。
          - error_message が None かつ is_valid=False → API 仕様変更または登録取消の可能性。
          - company_name/registration_date が不一致 → 公表データ変更。定数を更新してください。
        """
        api_id = _get_api_id()
        numbers = [SKYMARK_T, VALID_FORMAT_UNREGISTERED_T]
        results = t_number_validator.check_batch(numbers, api_id)

        assert len(results) == 2, f"結果数が 2 件であるはず: {len(results)}"

        # 入力順保持の確認
        assert results[0].t_number == SKYMARK_T, (
            f"1 件目の t_number が {SKYMARK_T!r} であるはず: {results[0].t_number!r}"
        )
        assert results[1].t_number == VALID_FORMAT_UNREGISTERED_T, (
            f"2 件目の t_number が {VALID_FORMAT_UNREGISTERED_T!r} であるはず: "
            f"{results[1].t_number!r}"
        )

        # valid/invalid 突合
        assert results[0].is_valid is True, (
            f"スカイマーク（1 件目）が is_valid=False になりました。"
            f" is_valid={results[0].is_valid!r}, company_name={results[0].company_name!r},"
            f" error_message={results[0].error_message!r}。"
            f" error_message が None でなければネットワーク不調の可能性。"
        )
        assert results[1].is_valid is False, (
            "未登録番号（2 件目）が is_valid=True になりました。"
            "（実際に登録された場合はテストデータを変更してください）"
        )

        # batch 経路でのフィールドマッピング確認（M2 対応）
        # _match_batch_results → _build_result を通じて company_name / registration_date が
        # 正しく格納されることを live で直接検証する。
        assert results[0].company_name == SKYMARK_COMPANY_NAME, (
            f"batch 経路の company_name 期待値: {SKYMARK_COMPANY_NAME!r},"
            f" 実際: {results[0].company_name!r}。"
            f" 法人名称変更の場合は SKYMARK_COMPANY_NAME 定数を更新してください。"
        )
        assert results[0].registration_date == SKYMARK_REGISTRATION_DATE, (
            f"batch 経路の registration_date 期待値: {SKYMARK_REGISTRATION_DATE},"
            f" 実際: {results[0].registration_date}。"
            f" is_valid={results[0].is_valid!r}, error_message={results[0].error_message!r}"
        )
