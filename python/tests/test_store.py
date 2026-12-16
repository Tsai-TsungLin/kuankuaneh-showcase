"""資料層測試：交易收尾。"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

import pytest

from app.store.store import Store


class _FailingCommit:
    """包住真的連線，只讓 COMMIT 失敗（sqlite3.Connection 的方法不能直接替換）。"""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn

    def execute(self, sql: str, *args: Any) -> sqlite3.Cursor:
        if sql == "COMMIT":
            raise sqlite3.OperationalError("database is locked")
        return self.conn.execute(sql, *args)

    def __getattr__(self, name: str) -> Any:
        return getattr(self.conn, name)


def test_commit_failure_rolls_back(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """COMMIT 失敗時要 ROLLBACK，連線不能卡在交易裡（否則之後每次 BEGIN 都失敗）。"""
    st = Store(str(tmp_path / "t.db"))
    st.seed()
    real = st._conn()
    monkeypatch.setattr(st, "_conn", lambda: _FailingCommit(real))
    with pytest.raises(sqlite3.OperationalError):
        st.delete_list(1, "trip-0001")
    assert not real.in_transaction
    monkeypatch.undo()
    st.delete_list(1, "trip-0001")  # 同一條連線之後還能正常開交易
    st.close()
