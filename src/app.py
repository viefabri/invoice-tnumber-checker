"""Streamlit アプリのエントリポイント。

詳細設計書 §2.1 および画面フロー図 §1〜§5 に従い、サイドバーでの 3 ページ
切り替え（T番号チェック / 履歴確認 / 設定）と Application ID 未設定時の
警告バナー表示を行う。session_state の初期化も本ファイルで担う。
"""

from __future__ import annotations

import streamlit as st

from src.components import history_viewer, settings, t_number_checker
from src.services import credential_service
from src.utils import config


def _inject_custom_css() -> None:
    """非IT層向けの「青色カードUI」を再現するグローバル CSS を注入する。

    配色は `.streamlit/config.toml` の [theme] で固定済み（メイン淡青／サイドバー白
    ／プライマリ青）。ここでは寸法・カード装飾・タブのピル化・サイドバーナビの
    見た目を整える。Streamlit の内部 DOM 構造はバージョンで変わり得るため、本 CSS は
    Streamlit 1.57 系の構造を前提とする（破綻時は本関数のセレクタを調整する）。
    """
    st.markdown(
        """
        <style>
        /* 注: 配布版の Deploy/開発者メニュー非表示は config.toml の
           toolbarMode="minimal"（公式の安全な手段）だけで行う。以前ここで
           stToolbar / stDecoration を display:none にしたところ、サイドバーの
           展開コントロールごと隠れてメニューが操作不能になったため CSS 側は撤去。 */

        /* ===== 全体: 文字を一回り大きく・行間広め（非IT/高年齢層向け） ===== */
        html { font-size: 17px; }
        h1, h2, h3 { font-weight: 800; color: #1E293B; letter-spacing: .01em; }
        p, .stMarkdown { line-height: 1.7; }

        /* メインエリアにごく淡い青のグラデーション（モックの背景に寄せる） */
        [data-testid="stMain"] {
            background: linear-gradient(180deg, #F0F6FF 0%, #E6F0FC 100%);
        }

        /* ===== カード: st.container(border=True) を白い角丸パネルにする ===== */
        [data-testid="stVerticalBlockBorderWrapper"] {
            background: #FFFFFF !important;
            border: 1px solid #E3EAF6 !important;
            border-radius: 16px !important;
            box-shadow: 0 2px 10px rgba(31, 71, 136, 0.07) !important;
        }

        /* ===== ボタン: 角丸・押しやすいサイズ ===== */
        .stButton > button,
        .stDownloadButton > button,
        .stFormSubmitButton > button {
            border-radius: 10px;
            padding: 0.5rem 1.4rem;
            font-weight: 700;
        }

        /* ===== タブを青のピル型セグメントトグルにする（単票入力/ファイル一括） ===== */
        .stTabs [data-baseweb="tab-list"] {
            gap: 6px;
            background: #FFFFFF;
            padding: 6px;
            border-radius: 999px;
            border: 1px solid #E3EAF6;
            border-bottom: 1px solid #E3EAF6 !important;
        }
        .stTabs [data-baseweb="tab"] {
            border-radius: 999px;
            padding: 8px 26px;
            background: transparent;
            font-weight: 700;
        }
        .stTabs [data-baseweb="tab"][aria-selected="true"] {
            background: #2563EB !important;
        }
        .stTabs [data-baseweb="tab"][aria-selected="true"] * { color: #FFFFFF !important; }
        .stTabs [data-baseweb="tab-highlight"],
        .stTabs [data-baseweb="tab-border"] { display: none !important; }

        /* ===== サイドバー: 白背景＋ブランド見出し＋アイコンナビ ===== */
        section[data-testid="stSidebar"] { border-right: 1px solid #EDF1F8; }
        .app-brand-title { font-size: 1.3rem; font-weight: 800; color: #1E293B; }
        .app-brand-sub  { font-size: .82rem; color: #2563EB; margin: 2px 0 .4rem; }

        /* メニュー（st.radio）を縦並びのナビ項目に */
        section[data-testid="stSidebar"] div[role="radiogroup"] { gap: 4px; }
        section[data-testid="stSidebar"] div[role="radiogroup"] > label {
            display: flex; align-items: center;
            width: 100%; margin: 0;
            padding: 10px 12px; border-radius: 10px; cursor: pointer;
        }
        section[data-testid="stSidebar"] div[role="radiogroup"] > label:hover {
            background: #F2F6FD;
        }
        /* 注: 以前ここで `> div:first-child { display:none }` によりラジオの丸を
           隠そうとしたが、Streamlit 1.57 の DOM ではメニュー項目ごと消えたため撤去。
           丸は残すが、ナビ風の余白・ハイライトで十分メニューらしく見える。 */
        /* 選択中の項目を淡い青の角丸ハイライトに */
        section[data-testid="stSidebar"] div[role="radiogroup"] > label:has(input:checked) {
            background: #E3ECFB; font-weight: 700;
        }
        section[data-testid="stSidebar"] div[role="radiogroup"] > label:has(input:checked) * {
            color: #1E40AF !important;
        }
        </style>
        """,
        unsafe_allow_html=True,
    )


# サイドバーのナビ項目に付けるアイコン（label とは別に表示用へ付与する）。
_NAV_ICONS: dict[str, str] = {
    "T番号チェック": "📄",
    "履歴確認": "🕑",
    "設定": "⚙️",
}


def _init_session_state() -> None:
    """画面間で共有する session_state キーを初期化する。

    画面フロー図 §5 の初期値テーブルに従う。既に値が入っているキーは上書きしない。
    """
    defaults: dict = {
        "api_id_verified": False,
        "db_warning_dismissed": False,
        "single_result": None,
        "batch_results": [],
        "uploaded_df": None,
        "uploaded_sheet_names": [],
        "uploaded_filename": None,
        "use_today": True,
        "ref_date_from": None,
        "ref_date_to": None,
        "history_start_date": None,
        "history_end_date": None,
        "history_t_number": "",
        "archive_confirm_pending": False,
    }
    for key, default in defaults.items():
        if key not in st.session_state:
            st.session_state[key] = default


def _render_db_location_warning() -> None:
    """履歴 DB がネットワークドライブ上にある場合に警告バナーを表示する。

    画面フロー図 §1 に従い × ボタンで一度閉じたら、その後は再表示しない
    （`db_warning_dismissed` フラグで制御）。
    """
    if st.session_state.get("db_warning_dismissed"):
        return
    db_location_warning = config.check_db_location(config.get_db_path())
    if db_location_warning is None:
        return
    col_msg, col_close = st.columns([10, 1])
    with col_msg:
        st.warning(db_location_warning, icon="⚠")
    with col_close:
        if st.button("×", key="db_warning_dismiss_button", help="この警告を閉じる"):
            st.session_state["db_warning_dismissed"] = True
            st.rerun()


def _render_api_key_banner() -> None:
    """Application ID 未設定時に画面上部へ警告バナーを表示する。"""
    if credential_service.get_api_id() is None:
        # st.warning() はデフォルトで警告アイコンを付与するため、
        # 文字列側に ⚠ を書かない（二重表示防止）。
        st.warning(
            "Application ID が未設定です。"
            " T番号チェック機能を使用するには「設定」画面で登録してください。",
        )


def main() -> None:
    """Streamlit アプリのエントリポイント。"""
    st.set_page_config(
        page_title="経理業務アシスタント",
        layout="wide",
        # サイドバー（メニュー）を常に開いた状態で起動する。
        initial_sidebar_state="expanded",
    )
    _inject_custom_css()
    _init_session_state()

    _render_db_location_warning()

    st.sidebar.markdown(
        '<div class="app-brand-title">T番号チェッカー</div>'
        '<div class="app-brand-sub">インボイス管理ツール</div>',
        unsafe_allow_html=True,
    )
    page = st.sidebar.radio(
        "メニュー",
        ["T番号チェック", "履歴確認", "設定"],
        format_func=lambda name: f"{_NAV_ICONS[name]}  {name}",
        key="current_page",
    )

    _render_api_key_banner()

    if page == "T番号チェック":
        t_number_checker.render()
    elif page == "履歴確認":
        history_viewer.render()
    else:
        settings.render()


if __name__ == "__main__":
    main()
