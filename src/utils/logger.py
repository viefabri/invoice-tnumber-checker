"""プロジェクト共通ロガー。

詳細設計書 §6 ロギング設計に従い、INFO/WARNING/ERROR レベルで stderr に出力する。
環境変数 `LOG_LEVEL=DEBUG` が指定されたときは DEBUG レベルに切り替わる。
"""

from __future__ import annotations

import logging
import os
import sys

_FORMAT = "%(asctime)s | %(levelname)s | %(name)s | %(message)s"
_DATEFMT = "%Y-%m-%d %H:%M:%S"
_CONFIGURED: bool = False


def _configure_root_handler() -> None:
    """ルートロガーに stderr ハンドラを1度だけ取り付ける。"""
    global _CONFIGURED
    if _CONFIGURED:
        return

    level_name = os.environ.get("LOG_LEVEL", "INFO").upper()
    level = getattr(logging, level_name, logging.INFO)

    handler = logging.StreamHandler(stream=sys.stderr)
    handler.setFormatter(logging.Formatter(fmt=_FORMAT, datefmt=_DATEFMT))

    root = logging.getLogger()
    root.setLevel(level)
    root.addHandler(handler)

    _CONFIGURED = True


def get_logger(name: str) -> logging.Logger:
    """プロジェクト共通ロガーを返す。

    ハンドラは初回呼び出し時にプロセス全体で1度だけ設定される。

    Args:
        name: ロガー名（通常は呼び出し側モジュールの `__name__`）。

    Returns:
        設定済みの `logging.Logger` インスタンス。
    """
    _configure_root_handler()
    return logging.getLogger(name)
