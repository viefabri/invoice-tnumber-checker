"""プロジェクト共通の定数定義。

詳細設計書 §2.9（後者: src/utils/constants.py）に従う。
"""

MAX_BATCH_SIZE: int = 500
API_TIMEOUT_SECONDS: int = 10
API_INTERVAL_SECONDS: float = 1.0
T_NUMBER_PATTERN: str = r"\AT[0-9]{13}\Z"

# 国税庁 Web-API の 1 リクエストあたり最大 T 番号件数（API_specification.md §1.3）
API_MAX_NUMBERS_PER_REQUEST: int = 10
# 国税庁 Web-API ベース URL（API_specification.md §1.1）
NTA_API_BASE_URL: str = "https://web-api.invoice-kohyo.nta.go.jp"
# 番号照会エンドポイントのパス（API_specification.md §1.3）。
# 旧パス方式（番号をパスに埋め込む形式）は誤り（404）。クエリパラメータ方式が正しい。
NTA_API_NUM_PATH: str = "/1/num"
# 応答形式 type=21（JSON）を採用（API_specification.md §1.1/§1.3）。
NTA_API_RESPONSE_TYPE: str = "21"
# 接続確認用テスト T 番号（API_specification.md §1.3・詳細設計書 §2.9 validate_api_id）。
# 実在しない番号だがチェックデジットは正常（odd=28, even=44, rem=0, expected=9 → 9 で一致）。
# 接続確認は validate_format を迂回して API を直接叩くため、実 API が HTTP 200 を
# 返す（=認証成立を判定できる）正規フォーマットの番号を採用する。
VALIDATION_TEST_T_NUMBER: str = "T9234567890123"

# 照合基準日の指定可能範囲（API_specification.md §1.4。当日〜最大50日前）
REFERENCE_DATE_MAX_RANGE_DAYS: int = 50

# 免責事項（利用規約第9条・API_specification.md §3）。結果画面・エクスポート CSV に明示する。
DISCLAIMER_TEXT: str = (
    "このサービスは、適格請求書発行事業者公表システムWeb-API機能を利用して"
    "取得した情報をもとに作成していますが、サービスの内容は国税庁によって"
    "保証されたものではありません。"
)

# CSV エクスポート末尾の免責行に付ける見出しラベル。免責文がデータ行・エラー内容と
# 紛らわしく見える問題への対策（法的文言 DISCLAIMER_TEXT 自体は変更しない）。
DISCLAIMER_CSV_LABEL: str = "【免責事項】"
