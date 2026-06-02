"""Streamlit 起動ランチャ（プロジェクトルート）。

`streamlit run src/app.py` だと Streamlit がスクリプトのディレクトリ（`src/`）のみを
sys.path に載せるため `from src...` の絶対 import が `ModuleNotFoundError` で落ちる。
本ランチャをプロジェクトルートに置き `uv run streamlit run app.py` で起動することで、
ルートが sys.path に載り `src` パッケージを解決できる。

念のためルートを sys.path 先頭へ明示追加し、起動経路に依存せず動くようにする。
"""

from __future__ import annotations

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from src.app import main  # noqa: E402  sys.path 調整後に import する必要があるため

main()
