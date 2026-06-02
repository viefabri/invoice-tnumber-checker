"""設定画面コンポーネント。

詳細設計書 §2.2 と画面フロー図 §2-a に従う。Application ID の登録（接続確認つき）・
削除・接続状況表示を提供する。入力値はパスワード扱いでマスクする。
"""

from __future__ import annotations

import streamlit as st

from src.services import credential_service


def render() -> None:
    """設定画面全体を描画する。"""
    st.header("設定")
    with st.container(border=True):
        _render_connection_status()
    with st.container(border=True):
        _render_api_key_form()
    st.caption(
        "Application ID の申請方法: "
        "[国税庁 適格請求書発行事業者公表サイト Web-API 申請ページ]"
        "(https://www.invoice-kohyo.nta.go.jp/web-api/)"
    )


def _render_connection_status() -> None:
    """現在の Application ID の状態を表示する。"""
    st.subheader("接続状況")
    api_id = credential_service.get_api_id()
    verified = st.session_state.get("api_id_verified", False)
    if api_id and verified:
        st.success("🟢 接続確認済み")
    elif api_id:
        st.warning("🟡 設定済み（未確認）")
    else:
        st.error("🔴 未設定")


def _render_api_key_form() -> None:
    """Application ID の入力・保存・削除フォームを描画する。"""
    st.subheader("Application ID の登録")
    with st.form("api_key_form"):
        api_id_value = st.text_input("Application ID", type="password", key="api_id_input")
        col_save, col_delete = st.columns(2)
        with col_save:
            save_clicked = st.form_submit_button("保存して接続確認", type="primary")
        with col_delete:
            delete_clicked = st.form_submit_button("削除（リセット）", type="secondary")

    if delete_clicked:
        _handle_delete()
    elif save_clicked:
        _handle_save(api_id_value)


def _handle_save(api_id_value: str) -> None:
    """入力された Application ID を接続確認し、成功時のみ保存する。"""
    if not api_id_value:
        st.warning("Application ID を入力してください。")
        return

    is_valid, msg = credential_service.validate_api_id(api_id_value)
    if is_valid:
        persisted = credential_service.save_api_id(api_id_value)
        st.session_state["api_id_verified"] = True
        if persisted:
            st.success("接続確認が取れました。ご利用いただけます。")
        else:
            st.warning(
                "接続確認が取れました。ただし、この環境では保存先（資格情報マネージャー）が"
                "見つからないため、今回の起動中のみ有効です。"
                "アプリを閉じると再入力が必要になります。"
            )
    else:
        st.session_state["api_id_verified"] = False
        st.error(msg)


def _handle_delete() -> None:
    """保存済みの Application ID を削除する。"""
    credential_service.delete_api_id()
    st.session_state["api_id_verified"] = False
    st.info("Application ID を削除しました。")
